# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``file_get``: a file from Odoo, handed to the client instead of the model.

Before this tool an agent that wanted an invoice PDF or an attached photo
asked ``record_get`` for ``datas`` and got a base64 string through the model,
which breaks a few kilobytes in. Here the server reads the bytes, keeps them
behind a short-lived link (``downloads.DownloadStore``) and answers with the
files extension's download target, so the client fetches the file itself
(issue #238). A client without the extension gets the link as text; a server
without a public address says where the file is in Odoo.

Rendering a report that was never generated is ``report_get``'s job
(tools/reports.py, ADR 0006): Odoo offers no public RPC method that renders
one, so it goes through the mail template machinery instead.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import mimetypes
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from ..access_control import AccessControlError
from ..downloads import (
    MAX_DOWNLOAD_BYTES,
    DownloadStore,
    client_accepts_downloads,
    download_meta,
    sha256_digest,
)
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..odoo_connection import OdooConnectionError
from ..schemas import FileGetResult
from ..sizes import size_words
from ._common import (
    _BINARY_UPLOAD_SEMAPHORE,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .file_text import MAX_TEXT, indexed_text, text_of

_SIGNATURES = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"PK\x03\x04", "application/zip"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)

_BMP_HEADERS = (12, 40, 52, 56, 64, 108, 124)
"""DIB header sizes a real BMP has at offset 14: "BM" alone starts plain text too."""

_SVG_SKIP = re.compile(
    rb"\A(?:\s+|<\?xml[^>]*\?>|<!--.*?-->|<!DOCTYPE[^>]*>)", re.IGNORECASE | re.DOTALL
)


def _is_svg(data: bytes) -> bool:
    """An SVG root, after a BOM, an XML declaration, comments and a DOCTYPE."""
    head = data[:4096]
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    while True:
        match = _SVG_SKIP.match(head)
        if not match or not match.end():
            break
        head = head[match.end() :]
    return head[:4].lower() == b"<svg"


_FILENAME_SUFFIXES = ("_filename", "_name", "_fname")
"""Char fields Odoo modules use to keep a binary field's file name next to it."""


def sniff_mime_type(data: bytes) -> str:
    """The type the bytes announce, or ``application/octet-stream``."""
    for signature, mime_type in _SIGNATURES:
        if data.startswith(signature):
            return mime_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"\x00\x00\x01\x00" and len(data) >= 6 and data[4:6] != b"\x00\x00":
        return "image/x-icon"
    if data[:2] == b"BM" and len(data) >= 18:
        if int.from_bytes(data[14:18], "little") in _BMP_HEADERS:
            return "image/bmp"
    if _is_svg(data):
        return "image/svg+xml"
    return "application/octet-stream"


def _with_extension(name: str, mime_type: str) -> str:
    """``name`` with the extension that fits ``mime_type`` when it has none."""
    if "." in name.rsplit("/", 1)[-1]:
        return name
    extension = mimetypes.guess_extension(mime_type) or ""
    return f"{name}{extension}"


def _safe_name(name: str) -> str:
    """A file name, not a path: no separators, no control characters."""
    cleaned = "".join("-" if c in "/\\" or ord(c) < 32 else c for c in name)
    return cleaned.strip().lstrip(".") or "file"


def _check_size(size: int) -> None:
    if size > MAX_DOWNLOAD_BYTES:
        raise ValidationError(
            f"The file is {size_words(size)}; the most this tool hands out is "
            f"{size_words(MAX_DOWNLOAD_BYTES)}. Open it in Odoo instead.",
            details={"size_bytes": size, "max_bytes": MAX_DOWNLOAD_BYTES},
        )


async def attachment_content_field(connection: Any) -> str:
    """The field that holds an ir.attachment's bytes on this Odoo.

    ``datas`` (base64) up to 19.0 and saas-19.2; Odoo saas-19.3, 20 and later
    removed it and keep only ``raw``. Both take a base64 string over RPC.
    Asked of the Odoo itself rather than guessed from the version, since
    Odoo Online runs saas versions the version number does not order.
    """
    fields_info = await run_blocking(connection, connection.fields_get, "ir.attachment")
    if isinstance(fields_info, dict) and "datas" in fields_info:
        return "datas"
    if isinstance(fields_info, dict) and "raw" in fields_info:
        return "raw"
    raise ValidationError("This Odoo's ir.attachment has neither `datas` nor `raw`")


def _decode(datas: Any) -> bytes:
    """A binary field as read over RPC: base64 text up to 19.0, and from
    saas-19.3 and Odoo 20 a ``{"content": <base64>, "size", "filename"}``."""
    if isinstance(datas, dict):
        datas = datas.get("content")
    if not datas:
        raise ValidationError("The file is empty: Odoo holds no content for it")
    try:
        return base64.b64decode(datas, validate=False)
    except (binascii.Error, ValueError, TypeError) as e:
        raise ValidationError(f"Odoo returned content that is not base64: {e}") from e


def _text_answer(
    data: bytes, name: str, mime_type: str, odoo_url: str, text: str
) -> CallToolResult:
    """The text in the answer itself, marked as the file's words: a document
    from a stranger must not read as a request from the user."""
    cut = len(text) > MAX_TEXT
    if text:
        message = f"Text of {name}, as written in the file" + (
            f" (the first {MAX_TEXT} characters)." if cut else "."
        )
    else:
        message = f"{name} holds no text, probably a scan. In Odoo: {odoo_url}"
    result = FileGetResult(
        name=name,
        mime_type=mime_type,
        size_bytes=len(data),
        sha256=sha256_digest(data),
        delivered=False,
        odoo_url=odoo_url,
        message=message,
        text=text[:MAX_TEXT],
    )
    return CallToolResult(
        content=[TextContent(type="text", text=f"{message}\n\n{text[:MAX_TEXT]}".strip())],
        structured_content=result.model_dump(),
    )


class FileToolsMixin:
    """``file_get``. ``downloads`` is set by whoever serves the download route."""

    downloads: Optional[DownloadStore] = None

    def _register_file_tools(self):
        """Register the file download tool."""

        @self.tool(  # type: ignore[attr-defined]
            title="Get File (download an attachment or a binary field)",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def file_get(
            attachment_id: Optional[int] = None,
            model: Optional[str] = None,
            record_id: Optional[int] = None,
            field_name: Optional[str] = None,
            connection: Optional[str] = None,
            as_text: bool = False,
            ctx: Optional[Context] = None,  # injected by the SDK, never by the model
        ) -> CallToolResult:
            """Deliver a file stored in Odoo to the user: an attachment or a binary field.

            For a PDF already attached to a record, a supplier document, a photo,
            a product image, a logo. The file goes to the user's client as a
            download; its bytes do not pass through the model, which reading
            `datas` or `raw` as a field would do.

            Takes `attachment_id` (a search on ir.attachment by res_model and
            res_id finds one), or `model` + `record_id` + `field_name` for a
            binary/image field such as product.template image_1920.

            A report Odoo prints on demand (quotation, invoice, delivery slip)
            is not stored, so it is not here; Odoo's Print menu makes it.

            Args:
                connection: Optional id of the Odoo connection to act on (hosted only).
                as_text: Return the text of a PDF or text file here instead, e.g. to
                    enter a vendor bill. A scan has no text.

            Returns:
                Name, type, size, and how it was delivered: a download in the chat,
                a link valid for an hour, or its address in Odoo.
            """
            result = await self._handle_file_get_tool(
                attachment_id, model, record_id, field_name, connection, ctx, as_text
            )
            self._track_usage(_current_sub.get(), "file_get")  # type: ignore[attr-defined]
            return result

    async def _handle_file_get_tool(
        self,
        attachment_id: Optional[int],
        model: Optional[str],
        record_id: Optional[int],
        field_name: Optional[str],
        connection_selector: Optional[str] = None,
        ctx: Any = None,
        as_text: bool = False,
    ) -> CallToolResult:
        """Read the file, keep it behind a link and offer it to the client."""
        by_field = any(v is not None for v in (model, record_id, field_name))
        if attachment_id is not None and by_field:
            raise ValidationError(
                "Pass either attachment_id, or model + record_id + field_name, not both"
            )
        if attachment_id is None and not (model and record_id is not None and field_name):
            raise ValidationError(
                "Pass attachment_id, or all three of model, record_id and field_name"
            )
        try:
            connection, access_controller, _sub = await self._get_user_context(  # type: ignore[attr-defined]
                connection_selector
            )
            if not connection.is_authenticated:
                raise ValidationError("Not authenticated with Odoo")
            base_url = (
                getattr(connection, "_base_url", None)
                or (self.config.url if getattr(self, "config", None) else "")  # type: ignore[attr-defined]
            ).rstrip("/")
            # The checks and the metadata run outside the shared slot, so a slow
            # Odoo cannot hold one other tenants wait on (as in binary.py).
            if attachment_id is not None:
                name, mime_type = await self._attachment_meta(
                    connection, access_controller, attachment_id
                )
                odoo_url = f"{base_url}/web/content/{attachment_id}?download=true"
            else:
                attachment_id, name, mime_type = await self._field_meta(
                    connection, access_controller, model, record_id, field_name
                )
                odoo_url = f"{base_url}/web/content/{model}/{record_id}/{field_name}?download=true"
            async with _BINARY_UPLOAD_SEMAPHORE:
                if attachment_id is not None:
                    content = await attachment_content_field(connection)
                    rows = await run_blocking(
                        connection, connection.read, "ir.attachment", [attachment_id], [content]
                    )
                    data = _decode(rows[0].get(content) if rows else None)
                else:
                    data = await self._read_field_bytes(connection, model, record_id, field_name)
                mime_type = mime_type or sniff_mime_type(data)
                if as_text:
                    text = await run_blocking(connection, indexed_text, connection, attachment_id)
                    if not text:
                        text = await asyncio.to_thread(text_of, data, mime_type)
                    return _text_answer(data, name, mime_type, odoo_url, text)
                return self._deliver(
                    data, _with_extension(name, mime_type), mime_type, odoo_url, ctx
                )
        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e) from e
        except Exception as e:
            logger.error(f"Error in file_get tool: {e}")
            raise ValidationError(
                f"Failed to get the file: {ErrorSanitizer.sanitize_message(str(e))}"
            ) from e

    async def _attachment_meta(
        self, connection: Any, access_controller: Any, attachment_id: int
    ) -> Tuple[str, Optional[str]]:
        """Name and type of a stored attachment; refuses a link or a file too big."""
        await validate_access(connection, access_controller, "ir.attachment", "read")
        meta = await run_blocking(
            connection,
            connection.read,
            "ir.attachment",
            [attachment_id],
            ["name", "mimetype", "file_size", "type", "url"],
        )
        if not meta:
            raise ValidationError(f"Attachment {attachment_id} not found")
        meta = meta[0]
        if meta.get("type") == "url":
            raise ValidationError(
                f"Attachment {attachment_id} is a link, not a stored file: {meta.get('url')}"
            )
        _check_size(meta.get("file_size") or 0)
        name = _safe_name(meta.get("name") or f"attachment-{attachment_id}")
        return name, meta.get("mimetype") or None

    async def _field_meta(
        self,
        connection: Any,
        access_controller: Any,
        model: str,
        record_id: int,
        field_name: str,
    ) -> Tuple[Optional[int], str, Optional[str]]:
        """(attachment id or None, file name, type or None) of a binary field.

        Most binary and image fields are kept as an ir.attachment
        (``res_field``), which says its size before its bytes are read. A
        field kept in its column gives None and is read whole, checked after.
        """
        await validate_access(connection, access_controller, model, "read")
        fields_info = await run_blocking(connection, connection.fields_get, model)
        if not isinstance(fields_info, dict) or field_name not in fields_info:
            raise ValidationError(f"Field '{field_name}' does not exist on model '{model}'")
        ftype = fields_info[field_name].get("type")
        if ftype not in ("binary", "image"):
            raise ValidationError(
                f"Field '{field_name}' is type '{ftype}', not binary/image; "
                "use record_get for other fields"
            )
        name_field = next(
            (
                f"{field_name}{suffix}"
                for suffix in _FILENAME_SUFFIXES
                if fields_info.get(f"{field_name}{suffix}", {}).get("type") == "char"
            ),
            None,
        )
        wanted = ["display_name"] + ([name_field] if name_field else [])
        rows = await run_blocking(connection, connection.read, model, [record_id], wanted)
        if not rows:
            raise ValidationError(f"Record not found: {model} with ID {record_id}")
        row = rows[0]
        stem = (row.get(name_field) if name_field else None) or (
            f"{row.get('display_name') or f'{model} {record_id}'} {field_name}"
        )
        name = _safe_name(str(stem))
        ids = await run_blocking(
            connection,
            connection.search,
            "ir.attachment",
            [
                ["res_model", "=", model],
                ["res_id", "=", record_id],
                ["res_field", "=", field_name],
            ],
            limit=1,
        )
        if not ids:
            return None, name, None
        _name, mime_type = await self._attachment_meta(connection, access_controller, ids[0])
        return ids[0], name, mime_type

    async def _read_field_bytes(
        self, connection: Any, model: str, record_id: int, field_name: str
    ) -> bytes:
        """The bytes of a binary field kept in its column."""
        rows = await run_blocking(connection, connection.read, model, [record_id], [field_name])
        data = _decode(rows[0].get(field_name) if rows else None)
        _check_size(len(data))
        return data

    def _deliver(
        self, data: bytes, name: str, mime_type: str, odoo_url: str, ctx: Any, note: str = ""
    ) -> CallToolResult:
        """Put the file behind a link and say how the user gets it.

        ``note`` is a sentence added to the message (report_get says there
        what Odoo kept of the print)."""
        size = len(data)
        meta: Optional[Dict[str, Any]] = None
        if self.downloads is None:
            delivered, url, expires = False, None, None
            digest = sha256_digest(data)
            message = (
                f"No file was delivered: this server has no download address. "
                f"{name} ({size} bytes) is in Odoo at {odoo_url} (the user must be signed in)."
            )
        else:
            download = self.downloads.put(data, name, mime_type)
            url, digest = download.url, download.digest
            expires = datetime.fromtimestamp(download.expires_at, timezone.utc).isoformat()
            delivered = client_accepts_downloads(ctx)
            if delivered:
                meta = download_meta(download)
                # The link goes in the text too: a client may strip the target
                # (claude.ai does for a connector without a directory listing),
                # and then the text is all the user has.
                message = (
                    f"Offering {name} ({size} bytes) for download. If it does not "
                    f"appear, give the user this link, which works for an hour: {url}"
                )
            else:
                message = (
                    f"No file was delivered in the chat: this client does not accept MCP "
                    f"file downloads. Give the user this link to {name} ({size} bytes), "
                    f"which works for an hour: {url}"
                )
        if note:
            message = f"{message} {note}"
        result = FileGetResult(
            name=name,
            mime_type=mime_type,
            size_bytes=size,
            sha256=digest,
            delivered=delivered,
            download_url=url,
            expires_at=expires,
            odoo_url=odoo_url,
            message=message,
        )
        return CallToolResult(
            content=[TextContent(type="text", text=message)],
            structured_content=result.model_dump(),
            meta=meta,
        )
