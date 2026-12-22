# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``/uploads/{token}`` when uploads go to a bucket (ADR 0005, decision 2).

- ``GET /uploads/{token}``: the upload page (``upload_batch_page.html``),
  for many files or a zip.
- ``GET /uploads/{token}/assets/<file>``: the shared library's drop zone
  (``odoo_open_file_upload/web``: Uppy, vendored there, ``upload.js``,
  ``upload.css``), served by this process, no CDN.
- ``POST /uploads/{token}/s3/<operation>``: the page's signing calls, the
  library's six (``put``, ``create``, ``part``, ``list``, ``complete``,
  ``abort``), answered by ``BatchSigner``. Each answers ``{"url": ...}``
  (plus ``key`` for a new file) or ``{"error": <reason>}``, and the browser
  makes the call on the bucket itself. The token is checked on every call,
  and every key it signs for sits under its own batch's prefix.

One route, as before: the admin package mounts what ``upload_route``
returns. The bytes never reach this process; ``PUT /uploads/{token}`` is
refused.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from odoo_open_file_upload import web
from odoo_open_file_upload.signer import OPERATIONS
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from . import upload_brand
from .uploads import MAX_UPLOAD_BYTES, UploadRefused

if TYPE_CHECKING:
    from .upload_s3 import S3UploadStore

ROUTE_PATH = "/uploads/{token}{rest:path}"

_PAGE = Path(__file__).with_name("upload_batch_page.html")
_ASSETS = {
    "upload.js": "text/javascript",
    "upload.css": "text/css",
    "vendor/uppy/uppy.min.js": "text/javascript",
    "vendor/uppy/uppy.min.css": "text/css",
}
MAX_SIGN_BODY = 4096


#: What an upload token is made of (base64url and dots).
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9_.-]{1,2048}")


def _page_headers(bucket_origin: str) -> dict:
    return {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src data:; "
            f"connect-src 'self' {bucket_origin}; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        ),
    }


def _json(body: dict, status: int) -> JSONResponse:
    return JSONResponse(body, status, headers={"Cache-Control": "no-store"})


def s3_upload_route(store: "S3UploadStore") -> Route:
    """The one route the bucket-backed upload page needs, signing included."""
    from .upload_s3 import MAX_BATCH_FILES, PART_BYTES

    root = web.path()

    async def handle(request: Request) -> Response:
        token = request.path_params["token"]
        rest = request.path_params.get("rest") or ""
        # The token goes into the page's HTML: anything but a token's own
        # characters is refused before it gets there.
        if not _TOKEN_CHARS.fullmatch(token):
            return Response("Not found.", 404)
        if rest.startswith("/assets/") and request.method == "GET":
            name = rest[len("/assets/") :]
            if name not in _ASSETS:
                return Response("Not found.", 404)
            return Response(
                (root / name).read_bytes(),
                media_type=_ASSETS[name],
                headers={
                    "Cache-Control": "public, max-age=86400",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        if rest in ("", "/") and request.method == "GET":
            try:
                store.page_payload(token)
                state = "open"
            except UploadRefused:
                state = "gone"
            body = _PAGE.read_text(encoding="utf-8")
            for name, value in {
                "{{STATE}}": state,
                "{{BASE}}": html.escape(f"/uploads/{token}", quote=True),
                "{{GONE}}": "This upload link has expired or does not exist.",
                "{{MAX_BATCH}}": str(store.max_batch_bytes),
                "{{MAX_FILE}}": str(MAX_UPLOAD_BYTES),
                "{{MAX_FILES}}": str(MAX_BATCH_FILES),
                "{{PART}}": str(PART_BYTES),
            }.items():
                body = body.replace(name, value)
            body = upload_brand.apply(body)
            return HTMLResponse(body, headers=_page_headers(store.bucket_origin))
        if rest.startswith("/s3/") and request.method == "POST":
            operation = rest[len("/s3/") :]
            if operation not in OPERATIONS:
                return _json({"error": "unknown_operation"}, 404)
            raw = await request.body()
            if len(raw) > MAX_SIGN_BODY:
                return _json({"error": "bad_request"}, 413)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return _json({"error": "bad_request"}, 400)
            # put, create and complete ask the bucket first: keep the loop free
            status, answer = await asyncio.to_thread(store.signer.handle, operation, token, body)
            return _json(answer, status)
        if request.method == "PUT" and rest in ("", "/"):
            return Response("This server takes files on its upload page, not here.", 405)
        return Response("Not found.", 404)

    from .downloads import redact_download_tokens

    redact_download_tokens("uvicorn.access")
    return Route(ROUTE_PATH, handle, methods=["GET", "PUT", "POST"], name="upload")
