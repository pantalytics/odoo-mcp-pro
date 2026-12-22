# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``file_upload``: a file the user gave the chat, into Odoo, past the model.

The upload half of issue #238 (and #155). ``binary_field_set`` needs a public
URL, and ``record_create`` on ir.attachment with ``datas`` makes the model
type base64, which breaks past a few kilobytes. Here the file argument is
marked ``x-mcp-file`` (uploads.py), so the client describes the file and
sends its bytes to this server itself:

1. First call: the file's description, no bytes. Everything that can refuse
   the call (access, record, field) is checked now, so nobody uploads for a
   call that cannot run. The answer is ``input_required`` with an upload
   target.
2. The client PUTs the bytes to ``/uploads/<token>``.
3. Second call: the same arguments and the state. The bytes are checked
   against the announced size and digest, then written: as an ir.attachment
   on the record, or into the binary field named.

A client that does not declare upload is told to use binary_field_set with a
URL; there is no path where the model carries the bytes.
"""

from __future__ import annotations

import base64
import re
import shlex
from typing import Annotated, Any, Dict, Literal, Optional, Union

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, InputRequiredResult, TextContent, ToolAnnotations
from pydantic import WithJsonSchema

from ..access_control import AccessControlError
from ..downloads import sha256_digest
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..odoo_connection import OdooConnectionError
from ..sizes import size_words
from ..uploads import (
    FILE_ARGUMENT_SCHEMA,
    MAX_UPLOAD_BYTES,
    UploadRefused,
    UploadStore,
    call_fingerprint,
    client_accepts_uploads,
    upload_meta,
)
from ._common import (
    _BINARY_UPLOAD_SEMAPHORE,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .file_content import checked_mime_type
from .files import _safe_name, attachment_content_field, sniff_mime_type
from .upload_batch import BatchFileArgument, batch_page_link, maybe_await

_MIME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$")
"""type/subtype, nothing else: it becomes an HTTP header and part of a command."""

FileArgument = Annotated[Dict[str, Any], WithJsonSchema(FILE_ARGUMENT_SCHEMA)]


def upload_link(state_id: str, target: Dict[str, Any], file: Dict[str, Any]) -> CallToolResult:
    """The upload target as text, for a client without the files extension."""
    mime = target["headers"]["Content-Type"]
    # Nothing from the file's description goes into the command unquoted: a
    # name can come from an email, and the agent runs this in a shell.
    # Every header of the target goes along: a bucket's URL signs some of
    # them (x-amz-acl) and refuses a PUT without them.
    headers = " ".join(f"-H {shlex.quote(f'{k}: {v}')}" for k, v in target["headers"].items())
    curl = (
        f"curl -sS --fail -X PUT --data-binary @PATH_TO_FILE {headers} {shlex.quote(target['url'])}"
    )
    message = (
        f"Nothing is written yet. Upload the file's bytes ({file['size']} bytes exactly) "
        f"to this link, which works for an hour. Upload it once. Put the file's local "
        f"path, shell-quoted, in place of PATH_TO_FILE:\n{curl}\n"
        f"Then call file_upload again with the same arguments and "
        f'upload_id="{state_id}". Do not paste the file\'s content anywhere. If you '
        f"cannot run a command, ask the user for a public URL and use binary_field_set."
    )
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        structured_content={
            "status": "upload_needed",
            "upload_url": target["url"],
            "upload_method": "PUT",
            "content_type": mime,
            "upload_headers": dict(target["headers"]),
            "upload_id": state_id,
            "curl": curl,
            "message": message,
        },
    )


def _check_file(file: Dict[str, Any]) -> None:
    """A file description the model or client sent: refuse what cannot be one."""
    size = file.get("size") if isinstance(file, dict) else None
    if not isinstance(size, int) or not file.get("id"):
        raise ValidationError(
            "`file` must be the file object your client gives you; leave it out to get a "
            "page link the user drops the file on"
        )
    if size <= 0:
        raise ValidationError("The file is empty")
    if not _MIME_RE.match(str(file.get("mimeType") or "")):
        raise ValidationError("`file.mimeType` must be a MIME type such as application/pdf")
    if size > MAX_UPLOAD_BYTES:
        raise ValidationError(
            f"The file is {size_words(size)}; the most this tool takes is "
            f"{size_words(MAX_UPLOAD_BYTES)}",
            details={"size_bytes": size, "max_bytes": MAX_UPLOAD_BYTES},
        )


def upload_page_link(state_id: str, page: str) -> CallToolResult:
    """A page the user opens to drop the file on, for a chat that cannot pass one."""
    message = (
        f"Nothing is written yet. Give the user this link and ask them to drop the file "
        f"there (it works for an hour, for one file): {page}\n"
        f"When they say it is done, call file_upload again with the same arguments and "
        f'upload_id="{state_id}".'
    )
    return CallToolResult(
        content=[TextContent(type="text", text=message)],
        structured_content={
            "status": "upload_needed",
            "upload_page": page,
            "upload_id": state_id,
            "message": message,
        },
    )


class UploadToolsMixin:
    """``file_upload``. ``uploads`` is set by whoever serves the upload route."""

    uploads: Optional[UploadStore] = None

    def _register_upload_tools(self):
        """Register the file upload tool."""

        @self.tool(  # type: ignore[attr-defined]
            title="Attach File (upload a file the user gave you)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=True,  # with field_name it overwrites the field
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def file_upload(
            model: str,
            record_id: int,
            file: Optional[FileArgument] = None,
            field_name: Optional[str] = None,
            upload_id: Optional[str] = None,
            batch_file: Optional[BatchFileArgument] = None,
            via: Optional[Literal["direct", "page"]] = None,
            connection: Optional[str] = None,
            ctx: Optional[Context] = None,  # injected by the SDK, never by the model
        ) -> Union[CallToolResult, InputRequiredResult]:
            """Put a file the user gave you into Odoo: as an attachment on a record,
            or into a binary/image field.

            Use this for: a PDF, receipt, photo or spreadsheet the user dropped
            in the chat that belongs on a sale order, invoice, lead, contact,
            task. Pass the file object your client gives you for the upload;
            its bytes go to the server directly and never through you. Do NOT
            base64-encode a file or paste its content.

            Without `field_name` the file becomes an attachment on the record
            (it shows in the record's chatter and attachments). With
            `field_name` it is written into that Binary/Image field and
            replaces what was there (e.g. product.template image_1920).

            The user put a file in the chat but your client gives you no file
            object (most chats): call without `file`. You get a link to a page
            where the user drops the file; give them the link, and when they
            say it is done call again with the same arguments and `upload_id`.
            Never paste or retype a file's content. On a server with an
            upload bucket that page takes many files or a zip: list them
            with file_batch_list and pass each as `batch_file`.

            Two ways in, and the user may choose: `via="direct"` takes the
            file the client passes here; `via="page"` gives a link to a page
            to drop one file, many, or a zip on. Unset, a file object means
            direct and no file means the page; offer the user the other one
            when it fits better ("I can take it here, or give you a page for
            many files or a zip").

            A file on disk (you have a shell, the client gives you no file
            object): describe it yourself, {"id": "f1", "name": "bon.pdf",
            "mimeType": "application/pdf", "size": <bytes>}, plus
            {"digest": {"algorithm": "sha-256", "value": <base64url, no
            padding>}} if you can. The answer is an upload link and an
            `upload_id`: PUT the file there with the curl command it gives,
            then call this tool again with the same arguments and `upload_id`.
            The bytes never pass through you.

            Args:
                model: Odoo model of the record, e.g. 'sale.order'.
                record_id: ID of the record.
                file: The file to upload, as your client provides it, or as you
                    describe a file on disk. Leave it out for an upload page.
                field_name: Optional. A Binary or Image field to write instead
                    of adding an attachment.
                upload_id: Only on the second call after an upload link: the
                    `upload_id` the first call gave you.
                batch_file: One file of an upload batch, {"batch": <batch id>,
                    "name": <name from file_batch_list>}, in place of `file`.
                via: Optional. "direct" (the file object you pass) or "page"
                    (a link for the user). Unset: chosen from `file`.
                connection: Optional. Target a specific Odoo connection by the
                    id from server_info_get's `connections` list. Hosted
                    multi-tenant only; ignored when self-hosting.

            Returns:
                The attachment's id (or the field written), the file's name,
                size and SHA-256, and the record's URL.
            """
            if via == "direct" and file is None and not upload_id:
                raise ValidationError(
                    'via="direct" needs `file`, the file object your client gives you; '
                    'without one use via="page"'
                )
            if via == "page" and file is not None:
                raise ValidationError('via="page" takes no `file`: leave it out for the link')
            result = await self._handle_file_upload_tool(
                model,
                record_id,
                file,
                field_name,
                connection,
                ctx,
                upload_id=upload_id,
                batch_file=batch_file,
            )
            asked = isinstance(result, CallToolResult) and (
                (result.structured_content or {}).get("status") == "upload_needed"
            )
            if isinstance(result, CallToolResult) and not asked:
                self._track_usage(_current_sub.get(), "file_upload")  # type: ignore[attr-defined]
            return result

    async def _handle_file_upload_tool(
        self,
        model: str,
        record_id: int,
        file: Dict[str, Any],
        field_name: Optional[str],
        connection_selector: Optional[str] = None,
        ctx: Any = None,
        *,
        upload_id: Optional[str] = None,
        batch_file: Optional[Dict[str, Any]] = None,
    ) -> Union[CallToolResult, InputRequiredResult]:
        """Ask for the bytes on the first call, write them on the second.

        A client with the files extension carries the state itself
        (``requestState``). Any other client gets the upload target as a link
        and an ``upload_id`` it passes back, the same state by another road.
        """
        if batch_file is not None and (file is not None or upload_id):
            raise ValidationError("Pass `batch_file` alone, without `file` or `upload_id`")
        if file is not None:
            _check_file(file)
        state = (getattr(ctx, "request_state", None) if ctx is not None else None) or upload_id
        try:
            connection, access_controller, sub = await self._get_user_context(  # type: ignore[attr-defined]
                connection_selector, writes=True
            )
            call = call_fingerprint(
                "file_upload",
                {
                    "model": model,
                    "record_id": record_id,
                    "file": file,
                    "field_name": field_name,
                    "connection": connection_selector,
                },
            )
            if batch_file is not None:
                return await self._write_batch_file(
                    connection, access_controller, sub, model, record_id, field_name, batch_file
                )
            if state is None:
                if self.uploads is None:
                    raise ValidationError(
                        "This server takes no uploads (it has no public address). Ask the "
                        "user for a public URL to the file and use binary_field_set, or to "
                        "attach it in Odoo itself."
                    )
                await self._check_target(
                    connection, access_controller, model, record_id, field_name
                )
                if file is None:
                    state_id, page = self.uploads.ask_page(sub, call)
                    if getattr(self.uploads, "object_storage", False):
                        return batch_page_link(state_id, page)
                    return upload_page_link(state_id, page)
                state_id, targets = self.uploads.ask(sub, call, [file])
                if client_accepts_uploads(ctx):
                    return InputRequiredResult(request_state=state_id, meta=upload_meta(targets))
                return upload_link(state_id, targets[0], file)
            if self.uploads is None:
                raise ValidationError("This server takes no uploads")
            if file is None:
                got = (await maybe_await(self.uploads.take_received(state, sub, call)))["page"]
                mime = got.mime_type if _MIME_RE.match(got.mime_type or "") else None
                file = {
                    "id": "page",
                    "name": got.name or "upload",
                    "mimeType": mime or sniff_mime_type(got.data),
                }
                data = got.data
            else:
                data = (await maybe_await(self.uploads.take(state, sub, call)))[str(file["id"])]
            async with _BINARY_UPLOAD_SEMAPHORE:
                result = await self._write_file(
                    connection, model, record_id, field_name, file, data
                )
            # Who sent what where, for a question about a file later on: the
            # subject, the size and the hash, never the content or its name.
            logger.info(
                "file_upload: %s wrote %d bytes sha256=%s to %s(%s)%s",
                sub,
                len(data),
                result.structured_content["sha256"],
                model,
                record_id,
                f".{field_name}" if field_name else "",
            )
            return result
        except UploadRefused as e:
            return CallToolResult(content=[TextContent(type="text", text=str(e))], is_error=True)
        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in file_upload tool: {e}")
            raise ValidationError(
                f"Failed to attach the file: {ErrorSanitizer.sanitize_message(str(e))}"
            ) from e

    async def _write_batch_file(
        self,
        connection: Any,
        access_controller: Any,
        sub: str,
        model: str,
        record_id: int,
        field_name: Optional[str],
        batch_file: Dict[str, Any],
    ) -> CallToolResult:
        """One file of a batch into Odoo, then out of the batch."""
        await self._check_target(connection, access_controller, model, record_id, field_name)
        async with _BINARY_UPLOAD_SEMAPHORE:
            got, data = await self._read_batch_file(sub, batch_file)  # type: ignore[attr-defined]
            file = {"id": "batch", "name": got.name.rsplit("/", 1)[-1], "mimeType": got.mime_type}
            result = await self._write_file(connection, model, record_id, field_name, file, data)
        await self._consume_batch_file(sub, batch_file, got)  # type: ignore[attr-defined]
        logger.info(
            "file_upload: %s wrote %d bytes sha256=%s from a batch to %s(%s)%s",
            sub,
            len(data),
            result.structured_content["sha256"],
            model,
            record_id,
            f".{field_name}" if field_name else "",
        )
        return result

    async def _check_target(
        self,
        connection: Any,
        access_controller: Any,
        model: str,
        record_id: int,
        field_name: Optional[str],
    ) -> None:
        """Refuse before the upload what would be refused after it."""
        if field_name:
            await validate_access(connection, access_controller, model, "write")
        else:
            await validate_access(connection, access_controller, "ir.attachment", "create")
        # Not ["id"]: Odoo answers a read of only the id for a missing record too.
        if not await run_blocking(
            connection, connection.read, model, [record_id], ["display_name"]
        ):
            raise ValidationError(f"Record not found: {model} with ID {record_id}")
        if field_name:
            fields_info = await run_blocking(connection, connection.fields_get, model)
            info = fields_info.get(field_name) if isinstance(fields_info, dict) else None
            if info is None:
                raise ValidationError(f"Field '{field_name}' does not exist on model '{model}'")
            if info.get("type") not in ("binary", "image"):
                raise ValidationError(
                    f"Field '{field_name}' is type '{info.get('type')}', not binary/image"
                )
            if info.get("readonly"):
                raise ValidationError(f"Field '{field_name}' on '{model}' is readonly")

    async def _write_file(
        self,
        connection: Any,
        model: str,
        record_id: int,
        field_name: Optional[str],
        file: Dict[str, Any],
        data: bytes,
    ) -> CallToolResult:
        name = _safe_name(str(file.get("name") or f"file-{file['id']}"))
        image_field = False
        if field_name:
            fields_info = await run_blocking(connection, connection.fields_get, model)
            info = fields_info.get(field_name) if isinstance(fields_info, dict) else None
            image_field = (info or {}).get("type") == "image" or field_name.startswith("image_")
        mime_type = checked_mime_type(data, file.get("mimeType"), image_field=image_field)
        b64 = base64.b64encode(data).decode("ascii")
        base_url = (
            getattr(connection, "_base_url", None)
            or (self.config.url if getattr(self, "config", None) else "")  # type: ignore[attr-defined]
        ).rstrip("/")
        record_url = f"{base_url}/web#id={record_id}&model={model}&view_type=form"
        if field_name:
            await run_blocking(connection, connection.write, model, [record_id], {field_name: b64})
            message = (
                f"Wrote {name} ({len(data)} bytes, SHA-256 {sha256_digest(data)}) "
                f"to {model}({record_id}).{field_name}."
            )
            structured: Dict[str, Any] = {"field": field_name}
        else:
            content = await attachment_content_field(connection)
            vals = {"name": name, content: b64, "res_model": model, "res_id": record_id}
            if mime_type != "application/octet-stream" or file.get("mimeType"):
                vals["mimetype"] = mime_type
            attachment_id = await run_blocking(connection, connection.create, "ir.attachment", vals)
            message = (
                f"Attached {name} ({len(data)} bytes, SHA-256 {sha256_digest(data)}) "
                f"to {model}({record_id})."
            )
            structured = {"attachment_id": attachment_id}
        del b64
        structured.update(
            {
                "model": model,
                "record_id": record_id,
                "name": name,
                "size_bytes": len(data),
                "sha256": sha256_digest(data),
                "url": record_url,
                "message": message,
            }
        )
        return CallToolResult(
            content=[TextContent(type="text", text=message)], structured_content=structured
        )
