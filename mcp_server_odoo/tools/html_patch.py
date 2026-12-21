# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``html_field_patch``: change part of an html field without resending all of it (#257).

A larger edit to a Knowledge article or a task description meant rewriting
the whole field through the model: slow, costly in tokens, and an edit made
meanwhile was lost. Here the server reads the field, patches it
(html_sections.py) and writes it back within a moment. It checks the
record's write_date before writing and its write_uid after, which narrows
the window for a lost edit but does not close it: Odoo offers no atomic
compare-and-write over RPC.
"""

from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from ..access_control import AccessControlError
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..odoo_connection import OdooConnectionError
from . import html_sections
from ._common import _current_sub, logger, odoo_error_as_validation, run_blocking, validate_access

Operation = Literal["append", "replace_text", "replace_section"]


class HtmlPatchResult(BaseModel):
    """Result of patching an html field."""

    success: bool = Field(description="Whether the field was written")
    model: str = Field(description="Odoo model name")
    record_id: int = Field(description="Record ID that was patched")
    field: str = Field(description="The html field written")
    operation: str = Field(description="append, replace_text or replace_section")
    length_before: int = Field(description="The field's length in characters before")
    length_after: int = Field(description="The field's length in characters after")
    url: str = Field(description="Direct URL to the record in Odoo web interface")
    message: str = Field(description="What changed, in a sentence or two")


class HtmlPatchToolsMixin:
    """The html_field_patch tool."""

    def _register_html_patch_tools(self):
        @self.tool(  # type: ignore[attr-defined]
            title="Patch HTML Field",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # replaces part of the stored text
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def html_field_patch(
            model: str,
            record_id: int,
            field: str,
            operation: Operation,
            html: str,
            find: Optional[str] = None,
            heading: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> HtmlPatchResult:
            """Change part of an html field (a Knowledge article body, a task or
            product description) without sending the whole field again.

            Operations:
            - append: add `html` at the end.
            - replace_text: replace `find`, an exact passage of the field's
              stored HTML (tags included), by `html`. It must occur exactly
              once; otherwise nothing is written and the count is given.
              Pass html="" to delete the passage.
            - replace_section: replace the content under the heading whose
              text is `heading` (h1 to h6, case and spacing ignored), up to
              the next heading of the same or a higher level, by `html`. The
              heading stays. Refused when no heading or several match.

            The record is checked just before and after the write, so an
            edit made at the same moment is reported, not prevented.
            To rewrite the whole field, use record_update.

            Args:
                model: The Odoo model, e.g. 'knowledge.article'.
                record_id: The record's ID.
                field: An html field, e.g. 'body' or 'description'.
                operation: append, replace_text or replace_section.
                html: The HTML to add or to put in place.
                find: For replace_text: the exact passage to replace.
                heading: For replace_section: the heading's text.
                connection: Optional. Target a specific Odoo connection by the
                    id from server_info_get's `connections` list. Hosted
                    multi-tenant only; ignored when self-hosting.

            Returns:
                What changed, the field's new length and the record URL.
            """
            result = await self._handle_html_patch_tool(
                model, record_id, field, operation, html, find, heading, connection
            )
            self._track_usage(_current_sub.get(), "html_field_patch")  # type: ignore[attr-defined]
            return HtmlPatchResult(**result)

    async def _handle_html_patch_tool(
        self,
        model: str,
        record_id: int,
        field: str,
        operation: str,
        html: str,
        find: Optional[str] = None,
        heading: Optional[str] = None,
        connection_selector: Optional[str] = None,
    ) -> Dict[str, Any]:
        if html is None:
            raise ValidationError("`html` is required (use an empty string to delete)")
        if operation == "replace_text" and not find:
            raise ValidationError("replace_text needs `find`, the exact passage to replace")
        if operation == "replace_section" and not heading:
            raise ValidationError("replace_section needs `heading`, the heading's text")
        if operation not in ("append", "replace_text", "replace_section"):
            raise ValidationError("`operation` must be append, replace_text or replace_section")
        try:
            connection, access_controller, _sub = await self._get_user_context(  # type: ignore[attr-defined]
                connection_selector, writes=True
            )
            await validate_access(connection, access_controller, model, "write")
            if not connection.is_authenticated:
                raise ValidationError("Not authenticated with Odoo")
            info = await run_blocking(connection, connection.fields_get, model)
            meta = info.get(field) if isinstance(info, dict) else None
            if not isinstance(meta, dict):
                raise ValidationError(f"Field '{field}' does not exist on model '{model}'")
            if meta.get("type") != "html":
                raise ValidationError(
                    f"Field '{field}' is type '{meta.get('type')}', not html; "
                    "use record_update for it"
                )
            if meta.get("readonly") and meta.get("store") is False:
                raise ValidationError(f"Field '{field}' on '{model}' is computed and read-only")

            stamp = ["write_date"] if "write_date" in info else []
            rows = await run_blocking(
                connection, connection.read, model, [record_id], [field, *stamp]
            )
            if not rows:
                raise ValidationError(f"Record not found: {model} with ID {record_id}")
            current = rows[0].get(field)
            current = current if isinstance(current, str) else ""

            if operation == "append":
                new = html_sections.append(current, html)
                summary = f"Added {len(html)} characters at the end."
            elif operation == "replace_text":
                new = html_sections.replace_text(current, find or "", html)
                summary = f"Replaced a passage of {len(find or '')} characters by {len(html)}."
            else:
                new, old_len, new_len = html_sections.replace_section(current, heading or "", html)
                summary = (
                    f"Replaced the section under {heading!r} "
                    f"({old_len} characters) by {new_len} characters."
                )

            if stamp:
                again = await run_blocking(connection, connection.read, model, [record_id], stamp)
                if not again or again[0].get("write_date") != rows[0].get("write_date"):
                    raise ValidationError(
                        f"{model} {record_id} was changed while patching; nothing was written. "
                        "Call html_field_patch again."
                    )
            await run_blocking(connection, connection.write, model, [record_id], {field: new})
            warning = await self._overwrite_warning(connection, model, record_id, info)

            base_url = (
                getattr(connection, "_base_url", None)
                or (self.config.url if getattr(self, "config", None) else "")  # type: ignore[attr-defined]
            ).rstrip("/")
            return {
                "success": True,
                "model": model,
                "record_id": record_id,
                "field": field,
                "operation": operation,
                "length_before": len(current),
                "length_after": len(new),
                "url": f"{base_url}/web#id={record_id}&model={model}&view_type=form",
                "message": (
                    f"{summary} {field} went from {len(current)} to {len(new)} characters.{warning}"
                ),
            }
        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in html_field_patch tool: {e}")
            raise ValidationError(
                f"Failed to patch the field: {ErrorSanitizer.sanitize_message(str(e))}"
            ) from e

    async def _overwrite_warning(
        self, connection: Any, model: str, record_id: int, info: Dict[str, Any]
    ) -> str:
        """A sentence when someone else wrote the record right after us, else ""."""
        uid = getattr(connection, "uid", None)
        if "write_uid" not in info or not isinstance(uid, int) or isinstance(uid, bool):
            return ""
        try:
            rows = await run_blocking(
                connection, connection.read, model, [record_id], ["write_uid"]
            )
        except Exception as e:  # the write is done; the check is extra
            logger.debug("html_field_patch: no write_uid read back: %s", e)
            return ""
        last = rows[0].get("write_uid") if rows else None
        last_id = last[0] if isinstance(last, (list, tuple)) and last else last
        if isinstance(last_id, int) and last_id != uid:
            return (
                " Another user wrote this record at the same moment; their change may "
                "have been overwritten, or ours. Read the field to check."
            )
        return ""
