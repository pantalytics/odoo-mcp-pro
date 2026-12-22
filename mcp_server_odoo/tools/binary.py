"""Binary field upload MCP tool."""

from __future__ import annotations

import base64
from typing import Any, Dict, Optional

from mcp.types import ToolAnnotations

from ..access_control import AccessControlError
from ..downloads import sha256_digest
from ..error_handling import NotFoundError, ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..safe_fetch import fetch_bytes
from ..schemas import BinaryFieldResult
from ._common import (
    _AVATAR_FIELD_RE,
    _BINARY_UPLOAD_SEMAPHORE,
    MAX_BINARY_SIZE_BYTES,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .file_content import checked_mime_type
from .upload_batch import BatchFileArgument


class BinaryToolsMixin:
    """binary_field_set tool."""

    def _register_binary_tools(self):
        """Register binary field tool handlers with the MCP server."""

        # --- Binary Field Upload ---

        @self.tool(
            title="Set Binary Field (Upload Image/File to a Record Field)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # overwrites stored values
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def binary_field_set(
            model: str,
            record_id: int,
            field_name: str,
            source: Optional[str] = None,
            batch_file: Optional[BatchFileArgument] = None,
            connection: Optional[str] = None,
        ) -> BinaryFieldResult:
            """Upload bytes into a Binary or Image field on an existing record.

            Use this for: avatar/logo on res.partner, product images on product.template,
            company logo, attachment bytes on custom Binary fields.

            IMPORTANT — bytes must NOT pass through the model. `source` must be an
            http(s) URL; the server fetches the bytes from that URL directly and
            streams them to Odoo. Do NOT base64-encode a local file and paste it
            into this call — LLMs are for reasoning, not binary transport.

            If the user has a local file without a URL, direct them to upload it
            somewhere reachable first: a Google Drive share link (direct download),
            Dropbox direct link, S3 pre-signed URL, Imgur, etc. They then give you
            the URL.

            For BULK import of files/documents into Odoo, use the Documents app
            (`documents.document`) — users can drop files into a Documents folder
            directly through the Odoo UI or a share-link, and you can then query
            the resulting records via record_search.

            For res.partner avatars: pass field_name='image_1920'. The avatar_*
            fields are computed from image_1920 and auto-resize. If you pass
            'avatar_1920' this tool auto-redirects to 'image_1920' and warns.

            For a file the user gave you in the chat, use file_upload: it
            puts the file on a record (or into a binary field) without a URL
            and without the bytes passing through you. A file from an upload
            batch (file_batch_list) goes in with `batch_file` in place of
            `source`, e.g. product images matched by their file names.

            Args:
                model: Odoo model name (e.g. 'res.partner', 'product.template')
                record_id: ID of the record to update
                field_name: Binary or Image field name on that model
                source: http(s) URL the server will fetch. Max 25 MB.
                batch_file: Instead of `source`: {"batch": <batch id>, "name":
                    <name from file_batch_list>}, one file of an upload batch.
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Written field name, size in bytes, SHA-256 of the bytes, and record URL.
            """
            result = await self._handle_set_binary_field_tool(
                model, record_id, field_name, source, connection, batch_file=batch_file
            )
            self._track_usage(_current_sub.get(), "binary_field_set")
            return BinaryFieldResult(**result)

    async def _handle_set_binary_field_tool(
        self,
        model: str,
        record_id: int,
        field_name: str,
        source: Optional[str],
        connection_selector: Optional[str] = None,
        *,
        batch_file: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Handle binary_field_set tool request.

        Fetches bytes from `source` (http(s) URL only — data: URIs are rejected
        so bytes never pass through the LLM), validates the target field is
        Binary/Image, auto-redirects avatar_* writes to image_1920, and writes
        the base64 string via connection.write.
        """
        try:
            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_set_binary_field", model=model):
                await validate_access(connection, access_controller, model, "write")
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")
                if not field_name:
                    raise ValidationError("field_name is required")
                if bool(source) == (batch_file is not None):
                    raise ValidationError(
                        "Pass exactly one of `source` (an http(s) URL) and `batch_file`"
                    )

                # --- Refuse data: URIs ---
                # Reject data: URIs: they would force the LLM to carry the full
                # base64 payload in the tool call, which defeats the purpose of
                # this tool. The user should upload the file somewhere reachable
                # (Drive/Dropbox/S3/etc.) and pass the URL.
                if source and source.startswith("data:"):
                    raise ValidationError(
                        "data: URIs are not accepted. Bytes must not pass through the "
                        "LLM. Upload the file to a reachable URL (Google Drive share, "
                        "Dropbox direct link, S3 pre-signed URL, etc.) and pass the URL."
                    )
                # --- Validate record exists ---
                # Not ["id"]: Odoo answers a read of only the id with the id
                # itself, for a record that does not exist too.
                existing = await run_blocking(
                    connection, connection.read, model, [record_id], ["display_name"]
                )
                if not existing:
                    raise NotFoundError(f"Record not found: {model} with ID {record_id}")

                # --- Validate field type + auto-redirect avatar_* ---
                fields_info = await run_blocking(connection, connection.fields_get, model)
                if not isinstance(fields_info, dict):
                    raise ValidationError(f"Could not introspect fields of {model}")

                target_field = field_name
                warning: Optional[str] = None

                # Avatar fields on avatar.mixin are compute-only without inverse;
                # writing to them is a silent no-op. Redirect to image_1920 if present.
                if _AVATAR_FIELD_RE.match(field_name) and "image_1920" in fields_info:
                    target_field = "image_1920"
                    warning = (
                        f"'{field_name}' is a computed field without an inverse; "
                        f"wrote to 'image_1920' instead (avatar/image variants recompute automatically)"
                    )

                # product.product.image_1920 has a fall-through inverse: if the
                # template image is empty OR the template has only one active
                # variant, the write lands on product.template instead of the
                # variant. Use 'image_variant_1920' to force variant-specific
                # storage. Don't auto-redirect (user may legitimately want the
                # template-wide write); just warn.
                if (
                    model == "product.product"
                    and field_name == "image_1920"
                    and "image_variant_1920" in fields_info
                ):
                    warning = (
                        "writes to product.product.image_1920 may fall through to "
                        "product.template (if template image is empty or only one "
                        "active variant exists). Use field_name='image_variant_1920' "
                        "for guaranteed variant-specific storage."
                    )

                if target_field not in fields_info:
                    raise ValidationError(
                        f"Field '{target_field}' does not exist on model '{model}'"
                    )

                ftype = fields_info[target_field].get("type")
                if ftype not in ("binary", "image"):
                    raise ValidationError(
                        f"Field '{target_field}' is type '{ftype}', not binary/image"
                    )
                if fields_info[target_field].get("readonly"):
                    raise ValidationError(f"Field '{target_field}' on '{model}' is readonly")

                # --- Fetch and write, inside the memory cap ---
                # The slot is held only while the body is in memory (fetch,
                # base64, write): the connect and the checks above run outside
                # it, so a slow Odoo cannot hold a slot other tenants wait on.
                # fetch_bytes refuses private/internal hosts, re-checks every
                # redirect hop (SSRF) and has a total deadline.
                got = None
                async with _BINARY_UPLOAD_SEMAPHORE:
                    if batch_file is not None:
                        got, raw_bytes = await self._read_batch_file(sub, batch_file)
                    else:
                        raw_bytes = await fetch_bytes(source, max_bytes=MAX_BINARY_SIZE_BYTES)
                    if not raw_bytes:
                        raise ValidationError("Source produced zero bytes")
                    checked_mime_type(
                        raw_bytes,
                        None,
                        image_field=ftype == "image" or target_field.startswith("image_"),
                    )
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    success = await run_blocking(
                        connection, connection.write, model, [record_id], {target_field: b64}
                    )
                    del b64
                if got is not None:
                    await self._consume_batch_file(sub, batch_file, got)

                base_url = (
                    getattr(connection, "_base_url", None)
                    or (self.config.url if self.config else "")
                ).rstrip("/")
                record_url = f"{base_url}/web#id={record_id}&model={model}&view_type=form"

                sha256 = sha256_digest(raw_bytes)
                message = (
                    f"Wrote {len(raw_bytes)} bytes (SHA-256 {sha256}) "
                    f"to {model}({record_id}).{target_field}"
                )
                if warning:
                    message = f"{message}. Note: {warning}"

                return {
                    "success": bool(success),
                    "model": model,
                    "record_id": record_id,
                    "field": target_field,
                    "size_bytes": len(raw_bytes),
                    "sha256": sha256,
                    "url": record_url,
                    "message": message,
                }

        except ValidationError:
            raise
        except NotFoundError as e:
            raise ValidationError(str(e)) from e
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in binary_field_set tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to set binary field: {sanitized_msg}") from e
