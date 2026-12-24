"""The dial guard: a connection goes to the address that was checked.

Real servers on loopback, a DNS the test controls. `evil.example` answers with
the public server first and the internal one on every later lookup.
"""

import http.server
import json
import socket
import threading
import urllib.request
import xmlrpc.client

import httpx
import pytest

from mcp_server_odoo import dial_guard, version_detect
from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.dial_guard import DialRefused, GuardedTransport, guard_dials, open_url
from mcp_server_odoo.exceptions import OdooConnectionError
from mcp_server_odoo.odoo_connection import OdooConnection
from mcp_server_odoo.odoo_json2_connection import OdooJSON2Connection
from mcp_server_odoo.xmlrpc_transport import transport_for_url

PUBLIC, INTERNAL = "127.0.0.1", "127.0.0.2"
VERSION = {"version": "19.0", "version_info": [19, 0, 0, "final", 0, ""]}


class Server:
    """An Odoo of a few routes that remembers what it was asked."""

    def __init__(self, ip, port=0, redirect=None):
        self.seen = seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                status, out = 200, json.dumps(VERSION).encode()
                if redirect:
                    status, out = 302, b""
                elif self.path.startswith("/xmlrpc"):
                    out = xmlrpc.client.dumps(
                        ({"server_version": "17.0", "server_version_info": [17, 0]},),
                        methodresponse=True,
                    ).encode()
                    assert body
                elif self.path == "/mcp/auth/validate":
                    out = b'{"success": true, "data": {"valid": true, "user_id": 7}}'
                self.send_response(status)
                if redirect:
                    self.send_header("location", redirect)
                self.send_header("content-type", "text/xml")
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = _answer  # noqa: N815
            do_POST = _answer  # noqa: N815

            def log_message(self, *args):
                pass

        self.http = http.server.ThreadingHTTPServer((ip, port), Handler)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def servers():
    public = Server(PUBLIC)
    internal = Server(INTERNAL, public.port)
    yield public, internal
    public.close()
    internal.close()


@pytest.fixture(autouse=True)
def network(monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    real = socket.getaddrinfo
    lookups = []

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "evil.example":
            lookups.append(host)
            host = PUBLIC if len(lookups) == 1 else INTERNAL
        elif host == "inside.example":
            host = INTERNAL
        elif host == "gone.example":
            raise socket.gaierror(-2, "Name or service not known")
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(dial_guard, "_internal", lambda ip: str(ip) == INTERNAL)
    guard_dials(lambda host: True)
    yield lookups
    guard_dials(None)


def _dial_xmlrpc(url):
    proxy = xmlrpc.client.ServerProxy(f"{url}/xmlrpc/2/common", transport=transport_for_url(url, 5))
    return proxy.version()


def _dial_json2(url):
    conn = OdooJSON2Connection(OdooConfig(url=url, api_key="k", database="d"), timeout=5)
    conn.connect()
    conn._call("res.users", "context_get")


def _dial_validate(url):
    return open_url(urllib.request.Request(f"{url}/mcp/auth/validate"), 5).read()


def _dial_detect(url):
    assert version_detect._detect_via_web_version(url, 5) is not None


DIALS = [_dial_xmlrpc, _dial_json2, _dial_validate, _dial_detect]


@pytest.mark.parametrize("dial", DIALS)
def test_a_name_that_rebinds_reaches_the_checked_address(servers, dial):
    public, internal = servers
    dial(f"http://evil.example:{public.port}")
    assert public.seen and not internal.seen
    assert public.seen[0][1]["host"] == f"evil.example:{public.port}"


@pytest.mark.parametrize("dial", DIALS)
@pytest.mark.parametrize("host", ["inside.example", INTERNAL, "localhost", "gone.example"])
def test_an_internal_or_unknown_host_is_never_dialled(servers, dial, host):
    public, internal = servers
    with pytest.raises((OSError, OdooConnectionError, AssertionError)):
        dial(f"http://{host}:{public.port}")
    assert not public.seen and not internal.seen


@pytest.mark.parametrize("dial", DIALS)
def test_without_the_guard_a_local_odoo_works(servers, dial):
    guard_dials(None)
    dial(f"http://{INTERNAL}:{servers[0].port}")
    assert servers[1].seen


def test_a_host_the_guard_does_not_cover_is_dialled(servers):
    guard_dials(lambda host: host != "inside.example")
    _dial_xmlrpc(f"http://inside.example:{servers[0].port}")
    assert servers[1].seen


def test_the_checked_answer_outlives_a_dns_failure(network, monkeypatch):
    assert dial_guard.checked_addresses("evil.example") == [PUBLIC]
    monkeypatch.setattr(dial_guard, "CHECKED_TTL", 0)

    def down(*args, **kwargs):
        raise socket.gaierror(-3, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", down)
    assert dial_guard.checked_addresses("evil.example") == [PUBLIC]


def test_after_the_ttl_the_name_is_checked_again(network, monkeypatch):
    dial_guard.checked_addresses("evil.example")
    monkeypatch.setattr(dial_guard, "CHECKED_TTL", 0)
    with pytest.raises(DialRefused):
        dial_guard.checked_addresses("evil.example")


def test_a_url_two_parsers_read_differently_is_refused(network):
    for url in ("http://evil.example\\@inside.example/", "http://a@evil.example/"):
        with pytest.raises(DialRefused):
            dial_guard.curl_options(url)


async def test_the_httpx_transport_pins_and_keeps_the_name(servers):
    public, internal = servers
    url = f"http://evil.example:{public.port}/web/version"
    async with httpx.AsyncClient(transport=GuardedTransport()) as client:
        resp = await client.get(url)
        assert str(resp.url) == url
        with pytest.raises(httpx.ConnectError):
            await client.get(f"http://inside.example:{public.port}/")
    assert public.seen[0][1]["host"] == f"evil.example:{public.port}"
    assert not internal.seen


# --- the API key and a redirect ---


@pytest.mark.parametrize("guarded", [True, False])
def test_the_api_key_does_not_follow_a_redirect(monkeypatch, guarded):
    guard_dials((lambda host: True) if guarded else None)
    elsewhere = Server(PUBLIC)
    odoo = Server(PUBLIC, redirect=f"http://{PUBLIC}:{elsewhere.port}/mcp/auth/validate")
    try:
        conn = OdooConnection(
            OdooConfig(url=f"http://{PUBLIC}:{odoo.port}", api_key="the-key", username="me")
        )
        with pytest.raises(OdooConnectionError, match="302"):
            conn._authenticate_api_key_mcp("db")
        assert odoo.seen[0][1]["x-api-key"] == "the-key"
        assert not elsewhere.seen
        assert not conn.is_authenticated
    finally:
        odoo.close()
        elsewhere.close()


def test_the_api_key_check_still_signs_in(servers):
    conn = OdooConnection(
        OdooConfig(url=f"http://evil.example:{servers[0].port}", api_key="k", username="me")
    )
    assert conn._authenticate_api_key_mcp("db") is True
    assert conn.uid == 7
