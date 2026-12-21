# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``/uploads/{token}`` when uploads go to a bucket (ADR 0005, decision 2).

- ``GET /uploads/{token}``: the upload page (Uppy, vendored in
  ``static/uppy``), for many files or a zip.
- ``GET /uploads/{token}/assets/<file>``: Uppy's script and stylesheet,
  from this package, no CDN.
- ``POST /uploads/{token}/s3/<action>``: the page's signing calls: ``put``
  (one presigned PUT), ``create``, ``part``, ``complete``, ``abort`` and
  ``parts`` (a multipart upload), ``delete`` (a file removed again). Each
  answers ``{"url": ...}`` (plus ``key`` for a new file), and the browser
  makes the call on the bucket itself. The token is checked on every call,
  and every key it signs for sits under its own batch's prefix.

The bytes never reach this process; ``PUT /uploads/{token}`` is refused.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from .object_storage import ObjectStorageError
from .uploads import MAX_UPLOAD_BYTES, UploadRefused

if TYPE_CHECKING:
    from .upload_s3 import S3UploadStore

ROUTE_PATH = "/uploads/{token}{rest:path}"

_PAGE = Path(__file__).with_name("upload_batch_page.html")
_ASSETS = Path(__file__).with_name("static") / "uppy"
_ASSET_TYPES = {"uppy.min.js": "text/javascript", "uppy.min.css": "text/css"}
_ACTIONS = ("put", "create", "part", "complete", "abort", "parts", "delete")
MAX_SIGN_BODY = 4096


def _page_headers(bucket_origin: str) -> dict:
    return {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            f"connect-src 'self' {bucket_origin}; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        ),
    }


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status, headers={"Cache-Control": "no-store"})


def s3_upload_route(store: "S3UploadStore") -> Route:
    """The one route the bucket-backed upload page needs, signing included."""
    from .upload_s3 import MAX_BATCH_FILES, PART_BYTES

    async def handle(request: Request) -> Response:
        token = request.path_params["token"]
        rest = request.path_params.get("rest") or ""
        if rest.startswith("/assets/") and request.method == "GET":
            name = rest[len("/assets/") :]
            if name not in _ASSET_TYPES:
                return Response("Not found.", 404)
            return Response(
                (_ASSETS / name).read_bytes(),
                media_type=_ASSET_TYPES[name],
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
            base = f"/uploads/{token}"
            body = _PAGE.read_text(encoding="utf-8")
            for name, value in {
                "{{STATE}}": state,
                "{{BASE}}": base,
                "{{GONE}}": "This upload link has expired or does not exist.",
                "{{MAX_BATCH}}": str(store.max_batch_bytes),
                "{{MAX_FILE}}": str(MAX_UPLOAD_BYTES),
                "{{MAX_FILES}}": str(MAX_BATCH_FILES),
                "{{PART}}": str(PART_BYTES),
            }.items():
                body = body.replace(name, value)
            return HTMLResponse(body, headers=_page_headers(store.settings.origin))
        if rest.startswith("/s3/") and request.method == "POST":
            action = rest[len("/s3/") :]
            if action not in _ACTIONS:
                return _error("Unknown signing call.", 404)
            raw = await request.body()
            if len(raw) > MAX_SIGN_BODY:
                return _error("Request too large.", 413)
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return _error("Send JSON.", 400)
            if not isinstance(body, dict):
                return _error("Send a JSON object.", 400)
            try:
                payload = store.page_payload(token)
                if action in ("put", "create"):
                    await asyncio.to_thread(store.seed, payload)
                signed = store.sign(payload, action, body)
            except UploadRefused as e:
                status = 404 if "expired" in str(e) else 400
                if "too many" in str(e) or " over " in str(e):
                    status = 413
                return _error(str(e), status)
            except ObjectStorageError:
                return _error("The upload storage is not answering; try again.", 503)
            return JSONResponse(signed, headers={"Cache-Control": "no-store"})
        if request.method == "PUT" and rest in ("", "/"):
            return Response("This server takes files on its upload page, not here.", 405)
        return Response("Not found.", 404)

    from .downloads import redact_download_tokens

    redact_download_tokens("uvicorn.access")
    return Route(ROUTE_PATH, handle, methods=["GET", "PUT", "POST"], name="upload")
