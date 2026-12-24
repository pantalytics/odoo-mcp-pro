"""Connect to the address that was checked, not to a second answer from DNS.

A server that dials Odoo addresses other people typed checks each host first
(`safe_fetch.is_unreachable_host`). That check resolves the name, and the
connection that follows resolves it again: a name with a zero TTL can answer
with a public address the first time and an internal one the second. With the
guard on, the name is resolved here, every address is checked, and the
connection goes to one of those. TLS still verifies the certificate against
the name.

Off by default: a self-hosted server talks to the one Odoo its operator
configured, often on localhost or a LAN. A multi-tenant host switches it on
once at start with `guard_dials`. Every connection this package makes to an
Odoo goes through it: XML-RPC, JSON/2, the version and detection probes, and
the API key check. A name whose lookup fails is refused, never dialled.

Behind an outbound proxy the name is checked but not pinned: the proxy dials
it (see `safe_fetch`).
"""

from __future__ import annotations

import asyncio
import http.client
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from ipaddress import ip_address
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from curl_cffi import CurlOpt

from .safe_fetch import _internal, _proxied

# How long a checked answer is reused, so a busy connection does not look the
# name up on every call. The addresses in it passed the check, so reuse is safe.
CHECKED_TTL = 60.0
_CHECKED_MAX = 4096

_guard: Optional[Callable[[str], bool]] = None
_checked: Dict[str, Tuple[float, List[str]]] = {}
_lock = threading.Lock()

# What a host and port may look like. curl and urllib disagree about where the
# host ends in a URL with a backslash or userinfo, and then the host that was
# checked is not the one that is dialled.
_PLAIN_NETLOC = re.compile(r"[^\s\\@/?#]+\Z")


class DialRefused(OSError):
    """The guard refused this host: an internal address, or none at all."""


def guard_dials(applies: Optional[Callable[[str], bool]]) -> None:
    """Switch the guard on for every host `applies` says yes to; None is off."""
    global _guard
    _guard = applies
    with _lock:
        _checked.clear()


def checked_addresses(host: str) -> Optional[List[str]]:
    """The addresses of `host` that may be dialled, or None without a guard.

    Blocking: resolves the name. Raises DialRefused when any address is
    internal, the same rule as `is_unreachable_host`.
    """
    host = (host or "").strip("[]").lower()
    if _guard is None or not _guard(host):
        return None
    now = time.monotonic()
    with _lock:
        hit = _checked.get(host)
    if hit and now - hit[0] < CHECKED_TTL:
        return hit[1]
    if not host or host == "localhost" or host.endswith(".local"):
        raise DialRefused(f"{host!r} is a private or internal address")
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError) as e:
        if hit:
            return hit[1]  # DNS is having a moment; these passed the check
        raise DialRefused(f"Could not resolve host: {host}") from e
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    try:
        internal = any(_internal(ip_address(a)) for a in addresses)
    except ValueError:
        internal = True  # an address we cannot read is one we cannot check
    if internal or not addresses:
        raise DialRefused(f"{host!r} is a private or internal address")
    with _lock:
        if len(_checked) >= _CHECKED_MAX:
            _checked.clear()
        _checked[host] = (now, addresses)
    return addresses


def create_connection(address, timeout=None, source_address=None, **kwargs):
    """`socket.create_connection` that dials only checked addresses."""
    host, port = address
    addresses = checked_addresses(host)
    if addresses is None:
        return socket.create_connection(address, timeout, source_address, **kwargs)
    error: Optional[OSError] = None
    for ip in addresses:
        try:
            return socket.create_connection((ip, port), timeout, source_address, **kwargs)
        except OSError as e:
            error = e
    raise error or DialRefused(f"Could not connect to {host}")


def curl_options(url: str) -> Dict[CurlOpt, Any]:
    """The curl options that pin `url` to its checked addresses; {} without a
    guard. Ask again for every request: curl forgets the pin after one."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    addresses = checked_addresses(host)
    if addresses is None:
        return {}
    if not _PLAIN_NETLOC.match(parsed.netloc):
        raise DialRefused("The address has characters a host cannot have")
    try:
        ip_address(host)
        return {}  # a literal needs no lookup, so there is nothing to pin
    except ValueError:
        pass
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    ips = ",".join(f"[{a}]" if ":" in a else a for a in addresses)
    try:
        names = {host, host.encode("idna").decode("ascii")}
    except UnicodeError:
        raise DialRefused(f"Could not resolve host: {host}") from None
    return {CurlOpt.RESOLVE: [f"{name}:{port}:{ips}" for name in sorted(names)]}


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = create_connection


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = create_connection


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises the 3xx as an HTTPError


def open_url(request: urllib.request.Request, timeout: float):
    """Open a request that carries a credential: no redirect is followed.

    urllib sends every header of the request on to wherever a redirect
    points, an API key among them.
    """
    host = request.host.rsplit("@", 1)[-1]
    name = (urlparse(f"//{host}").hostname or "").lower()
    handlers: List[urllib.request.BaseHandler] = [_NoRedirect()]
    try:
        checked = checked_addresses(name)
    except DialRefused as e:
        raise urllib.error.URLError(e) from e
    if checked is not None and not _proxied(request.type, name):
        handlers += [_HTTPHandler(), _HTTPSHandler()]
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx transport that dials only checked addresses.

    For a caller with its own `httpx.AsyncClient`. The response keeps the URL
    that was asked for, so a relative redirect still joins against the name.
    """

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        try:
            addresses = await asyncio.to_thread(checked_addresses, host)
        except DialRefused as e:
            raise httpx.ConnectError(str(e), request=request) from e
        if addresses is None:
            return await super().handle_async_request(request)
        error: Optional[httpx.HTTPError] = None
        for ip in addresses:
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=ip),
                headers=request.headers,  # Host is set already, to the name
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": request.url.raw_host.decode()},
            )
            try:
                return await super().handle_async_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                error = e
        raise error or httpx.ConnectError(f"Could not connect to {host}", request=request)
