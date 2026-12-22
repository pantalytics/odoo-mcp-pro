# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``file_batch_list``: the files a person dropped on the upload page, one by one.

ADR 0005, decision 3: a batch is a list the AI works through. With an upload
bucket configured, ``file_upload`` without a file gives a page that takes
many files or a zip; this tool lists them (a zip's members read from its
central directory, never unpacked), and ``file_upload`` / ``binary_field_set``
take one of them per call as ``batch_file={"batch": ..., "name": ...}``. The
AI decides where each goes; there are no matching rules here.
"""

from __future__ import annotations

import inspect
from typing import Annotated, Any, Dict, Tuple

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from odoo_open_file_upload import BucketError
from pydantic import WithJsonSchema

from ..error_handling import ValidationError
from ..uploads import UploadRefused
from ._common import _current_sub

BATCH_FILE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "description": "One file of an upload batch: the batch id and the file's name exactly "
    "as file_batch_list gives it.",
    "properties": {"batch": {"type": "string"}, "name": {"type": "string"}},
    "required": ["batch", "name"],
    "additionalProperties": False,
}

BatchFileArgument = Annotated[Dict[str, Any], WithJsonSchema(BATCH_FILE_SCHEMA)]

MAX_LIST_LIMIT = 500


async def maybe_await(value: Any) -> Any:
    """The in-memory store answers at once, the bucket store asynchronously."""
    return await value if inspect.isawaitable(value) else value


def batch_page_link(state_id: str, page: str) -> CallToolResult:
    """The upload page for a batch: one file, many, or a zip."""
    message = (
        f"Nothing is written yet. Give the user this link and ask them to drop the files "
        f"there: one, many, or a zip (it works for 12 hours): {page}\n"
        f"When they say it is done: for one file, call file_upload again with the same "
        f'arguments and upload_id="{state_id}". For more, call file_batch_list with '
        f'batch="{state_id}" and put each file where it belongs with file_upload or '
        f'binary_field_set and batch_file={{"batch": "{state_id}", "name": <its name>}}.'
    )
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        structured_content={
            "status": "upload_needed",
            "upload_page": page,
            "upload_id": state_id,
            "batch": state_id,
            "message": message,
        },
    )


class UploadBatchToolsMixin:
    """``file_batch_list`` and the batch half of ``file_upload`` / ``binary_field_set``."""

    def _batch_store(self) -> Any:
        store = getattr(self, "uploads", None)
        if store is None or not getattr(store, "object_storage", False):
            raise ValidationError(
                "This server keeps no upload batches (no upload bucket is configured). "
                "Use file_upload without batch_file."
            )
        return store

    @staticmethod
    def _batch_ref(batch_file: Any) -> Tuple[str, str]:
        if (
            not isinstance(batch_file, dict)
            or not isinstance(batch_file.get("batch"), str)
            or not isinstance(batch_file.get("name"), str)
            or not batch_file["batch"]
            or not batch_file["name"]
        ):
            raise ValidationError(
                '`batch_file` must be {"batch": <batch id>, "name": <name from file_batch_list>}'
            )
        return batch_file["batch"], batch_file["name"]

    async def _read_batch_file(self, sub: str, batch_file: Any) -> Tuple[Any, bytes]:
        """(the batch file, its bytes): one file, streamed out of the bucket."""
        batch, name = self._batch_ref(batch_file)
        store = self._batch_store()
        try:
            return await store.batch_read(batch, sub, name)
        except UploadRefused as e:
            raise ValidationError(str(e)) from e
        except BucketError as e:
            raise ValidationError(f"The upload storage did not answer: {e}") from e

    async def _consume_batch_file(self, sub: str, batch_file: Any, file: Any) -> None:
        batch, _ = self._batch_ref(batch_file)
        await self._batch_store().batch_consume(batch, sub, file)

    def _register_upload_batch_tools(self):
        @self.tool(  # type: ignore[attr-defined]
            title="List Upload Batch (the files the user dropped on the upload page)",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        async def file_batch_list(
            batch: str,
            offset: int = 0,
            limit: int = 200,
        ) -> CallToolResult:
            """List the files in an upload batch: name, size, type.

            A batch is what the user dropped on the upload page that
            file_upload (called without `file`) gave you: one file, many, or
            a zip. A zip's own files are listed too, named
            "<zip name>/<path inside>", each with `zip` and `used`. A member
            whose path points outside the zip ("../" or an absolute path) is
            listed under a cleaned name with `unsafe_name`; use that name. A
            zip inside the zip has `zip_inside`: it is not opened, and goes
            into Odoo as one file.

            Then put each file where it belongs, one call per file:
            file_upload(model, record_id, batch_file={"batch": batch,
            "name": name}) for an attachment, or binary_field_set(...,
            batch_file=...) for an image or binary field (e.g. a product's
            image_1920, matched by its file name). A file used once is gone
            from the batch. `over_limit` files are too large for one call.

            Args:
                batch: The batch id (the `upload_id` file_upload gave you).
                offset: Skip this many entries (for a long batch).
                limit: At most this many entries (default 200, max 500).
            """
            _, _, sub = await self._get_user_context(None)  # type: ignore[attr-defined]
            store = self._batch_store()
            if offset < 0 or not 1 <= limit <= MAX_LIST_LIMIT:
                raise ValidationError(f"offset must be >= 0 and limit 1 to {MAX_LIST_LIMIT}")
            try:
                files = await store.batch_files(batch, sub)
            except UploadRefused as e:
                raise ValidationError(str(e)) from e
            except BucketError as e:
                raise ValidationError(f"The upload storage did not answer: {e}") from e
            page = files[offset : offset + limit]
            usable = [f for f in files if f.members is None and not f.used and not f.problem]
            message = f"{len(files)} entries in the batch, {len(usable)} still to put into Odoo" + (
                f"; showing {offset + 1}-{offset + len(page)}." if page else "."
            )
            if not files:
                message = (
                    "The batch is empty: nothing has arrived yet, or every file was used. "
                    "If the user is still sending, wait for them to finish."
                )
            self._track_usage(sub or _current_sub.get(), "file_batch_list")  # type: ignore[attr-defined]
            return CallToolResult(
                content=[TextContent(type="text", text=message)],
                structured_content={
                    "batch": batch,
                    "total": len(files),
                    "remaining": len(usable),
                    "offset": offset,
                    "files": [f.as_dict() for f in page],
                    "message": message,
                },
            )
