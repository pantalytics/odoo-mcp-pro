# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Hand a file to the client without its bytes passing through the model.

MCP's files extension (``io.modelcontextprotocol/files``, revision 2026-07-28)
lets a tool result carry a *download target*: a name, a type, a size, a
digest and an HTTPS URL. The client fetches the URL itself and shows the user
a file; the model only reads the text next to it. Claude documents the shape
at https://claude.com/docs/connectors/building/files.

This module is the server half of that: a short-lived store that keeps the
bytes a tool produced, the ``GET /downloads/{token}`` route that serves them, and
the two helpers a tool needs (``client_accepts_downloads`` and
``download_meta``). The store keeps bytes in this process's memory, so it
fits one server process; a URL dies with the process, which is fine for a
link that lives an hour anyway.

The rules the route follows are the client's (Claude's docs): status 200 with
the whole file or 206 for a ``Range``, never a redirect, no compression, the
same strong ``ETag`` on every response, and the URL carries its own
authorization (an unguessable token), so the target says ``credentials:
"omit"``.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

from mcp.server.extension import Extension
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

FILES_EXTENSION = "io.modelcontextprotocol/files"
"""The extension's identifier, in capabilities and in a result's ``_meta``."""

DOWNLOAD_PATH = "/downloads/{token}"
"""Where the store's files are served, below the server's public address.

Not ``/files/``: the hosted service routes that to the vault's attachments."""

DOWNLOAD_TTL_SECONDS = 3600
"""How long a link works. Claude's docs: 'keep the URL valid for about an hour'."""

MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
"""Largest single file a tool may hand out; the same cap as binary_field_set."""

MAX_DOWNLOAD_GETS = 10
"""How often one link serves the file. Enough for a client and a retry or
two; too few to turn a link into a way of handing a file to the world."""

MAX_STORE_BYTES = 256 * 1024 * 1024
"""All files held at once. Past it the oldest go first, links and all."""

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class FilesExtension(Extension):
    """Advertises the files extension: ``{}`` for downloads only, and
    ``{"upload": {}}`` when this server also takes files (uploads.py).

    Claude's docs: 'If you only return files, set it to `{}`.' A server
    without a public address (stdio) cannot take a file, so it says download
    only.
    """

    identifier = FILES_EXTENSION

    def __init__(self, *, upload: bool = False):
        self.upload = upload

    def settings(self) -> Dict[str, Any]:
        return {"upload": {}} if self.upload else {}


@dataclass(frozen=True)
class Download:
    """One file in the store: what the target says about it, and the bytes."""

    token: str
    url: str
    name: str
    mime_type: str
    data: bytes
    digest: str
    expires_at: float

    @property
    def size(self) -> int:
        return len(self.data)

    def target(self) -> Dict[str, Any]:
        """The download target, exactly the keys the extension defines."""
        return {
            "name": self.name,
            "mimeType": self.mime_type,
            "size": self.size,
            "digest": {"algorithm": "sha-256", "value": self.digest},
            "url": self.url,
            "credentials": "omit",
        }


def sha256_digest(data: bytes) -> str:
    """SHA-256 in base64url without padding, the form the extension asks for."""
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")


class DownloadStore:
    """Short-lived files in memory, each behind an unguessable URL.

    ``public_url`` is the address clients reach this server at (scheme, host
    and any path prefix), e.g. ``https://mcp.example.com``. It is required:
    there is no sensible guess for the address behind a reverse proxy.
    """

    def __init__(
        self,
        public_url: str,
        *,
        ttl_seconds: int = DOWNLOAD_TTL_SECONDS,
        max_bytes: int = MAX_STORE_BYTES,
        clock: Callable[[], float] = time.time,
    ):
        if not public_url or not public_url.startswith(("https://", "http://")):
            raise ValueError("public_url must be the server's http(s) address")
        self.public_url = public_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.max_bytes = max_bytes
        self._clock = clock
        self._files: "OrderedDict[str, Download]" = OrderedDict()
        self._gets: Dict[str, int] = {}
        self._held = 0

    def put(self, data: bytes, name: str, mime_type: str) -> Download:
        """Keep ``data`` for ``ttl_seconds`` and return its download target."""
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise ValueError(
                f"File is {len(data)} bytes; the most this server hands out is "
                f"{MAX_DOWNLOAD_BYTES} bytes"
            )
        self._expire()
        while self._files and self._held + len(data) > self.max_bytes:
            self._drop(next(iter(self._files)))
        token = secrets.token_urlsafe(32)
        download = Download(
            token=token,
            url=f"{self.public_url}{DOWNLOAD_PATH.format(token=token)}",
            name=name,
            mime_type=mime_type,
            data=data,
            digest=sha256_digest(data),
            expires_at=self._clock() + self.ttl_seconds,
        )
        self._files[token] = download
        self._held += len(data)
        return download

    def get(self, token: str) -> Optional[Download]:
        """The file behind ``token``, or None when it is unknown or expired."""
        self._expire()
        return self._files.get(token)

    def count_get(self, token: str) -> bool:
        """Count one GET of ``token``; False once it has served MAX_DOWNLOAD_GETS."""
        served = self._gets.get(token, 0)
        if served >= MAX_DOWNLOAD_GETS:
            return False
        self._gets[token] = served + 1
        return True

    def _expire(self) -> None:
        now = self._clock()
        for token in [t for t, d in self._files.items() if d.expires_at <= now]:
            self._drop(token)

    def _drop(self, token: str) -> None:
        download = self._files.pop(token)
        self._gets.pop(token, None)
        self._held -= download.size


def _content_disposition(name: str) -> str:
    """``attachment`` with the name in RFC 5987 form, safe for any character."""
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace('"', "'")
    ascii_name = ascii_name.replace("\\", "_").replace("\r", " ").replace("\n", " ")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


def _byte_range(header: str, size: int) -> Optional[tuple]:
    """(start, end) inclusive for one ``bytes=`` range, None to serve it all.

    Several ranges, or a range that cannot be read, get the whole file with
    200, which the client accepts.
    """
    match = _RANGE_RE.match(header.strip())
    if not match or size == 0:
        return None
    first, last = match.groups()
    if first == "" and last == "":
        return None
    if first == "":
        length = int(last)
        if length == 0:
            return None
        return max(size - length, 0), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        return None
    return start, end


def download_route(store: DownloadStore) -> Route:
    """``GET /downloads/{token}``: the bytes behind a download target."""

    async def serve(request: Request) -> Response:
        download = store.get(request.path_params["token"])
        if download is None:
            return Response("This download link has expired or does not exist.", 404)
        if request.method == "GET" and not store.count_get(download.token):
            return Response("This download link has been used up; ask for a new one.", 410)
        headers = {
            "Content-Disposition": _content_disposition(download.name),
            "ETag": f'"{download.digest}"',
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            # The type is whatever the Odoo user uploaded, served on this
            # server's origin: a sandbox keeps an HTML or SVG file inert.
            "Content-Security-Policy": "sandbox; default-src 'none'",
        }
        span = _byte_range(request.headers.get("range", ""), download.size)
        body = download.data
        status = 200
        if span is not None:
            start, end = span
            body = download.data[start : end + 1]
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{download.size}"
        if request.method == "HEAD":
            headers["Content-Length"] = str(len(body))
            return Response(None, status, headers=headers, media_type=download.mime_type)
        return Response(body, status, headers=headers, media_type=download.mime_type)

    redact_download_tokens("uvicorn.access")
    return Route(DOWNLOAD_PATH, serve, methods=["GET", "HEAD"], name="download")


# An upload token is the shared library's ``v1.<payload>.<signature>``: the
# dots are part of it, so the whole token goes, not only its ``v1``.
_TOKEN_IN_PATH = re.compile(r"(/(?:downloads|uploads)/)[A-Za-z0-9_.-]+")


class _RedactTokens(logging.Filter):
    """Keeps a working link out of the log: the token is its authorization."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_PATH.sub(r"\1<token>", a) if isinstance(a, str) else a
                for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_PATH.sub(r"\1<token>", record.msg)
        return True


def redact_download_tokens(logger_name: str) -> None:
    """Add the token redaction to a logger (an access log), once."""
    log = logging.getLogger(logger_name)
    if not any(isinstance(f, _RedactTokens) for f in log.filters):
        log.addFilter(_RedactTokens())


def client_accepts_downloads(ctx: Any) -> bool:
    """Whether this call's client declared the files extension's ``download``.

    On 2026-07-28 a client declares it per request; an older revision, or a
    client that declared nothing, gets no download target.
    """
    if ctx is None:
        return False
    try:
        capabilities = ctx.client_capabilities
    except Exception:
        return False
    extensions = getattr(capabilities, "extensions", None) if capabilities else None
    settings = extensions.get(FILES_EXTENSION) if isinstance(extensions, dict) else None
    return isinstance(settings, dict) and "download" in settings


def download_meta(download: Download) -> Dict[str, Any]:
    """The result ``_meta`` that offers ``download`` to the client."""
    return {FILES_EXTENSION: {"downloads": [download.target()]}}
