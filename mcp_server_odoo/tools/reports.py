# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Pantalytics B.V.
"""``report_list`` / ``report_get``: Odoo's Print menu, as two tools.

The gear icon on a record has a Print menu: "Quotation / Order" and
"PDF Quote" on a sale order, "Delivery Slip" on a transfer. ``report_list``
answers with that menu for a model or a record, and ``report_get`` renders
one entry and hands the PDF to the client the way ``file_get`` does, so the
bytes never pass through the model.

Printing goes through Odoo's mail template machinery (report_render.py),
because Odoo has no public RPC method that renders a report; ADR 0006 has the
version-by-version check. Both paths end in
``ir.actions.report._render_qweb_pdf``, the function the Print menu calls, so
whatever Odoo does on Print it does here too and no more: a report set to
keep its PDF (``attachment``) stores it on the record the first time, exactly
as Print does.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, ToolAnnotations

from ..access_control import AccessControlError
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..odoo_connection import OdooConnectionError
from ..schemas import PrintMenuEntry, ReportListResult
from ._common import (
    _BINARY_UPLOAD_SEMAPHORE,
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .files import _check_size, _safe_name, sniff_mime_type
from .print_menu import print_menu
from .report_render import render_report


class ReportToolsMixin:
    """``report_list`` and ``report_get``; delivery is ``FileToolsMixin._deliver``."""

    def _register_report_tools(self):
        """Register the Print menu tools."""

        @self.tool(  # type: ignore[attr-defined]
            title="List Reports (Odoo's Print menu for a record)",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def report_list(
            model: str,
            record_id: Optional[int] = None,
            connection: Optional[str] = None,
        ) -> ReportListResult:
            """List what Odoo's Print menu (gear icon) offers for a model or a record.

            Use this before report_get, to learn which reports exist: e.g. a
            sale.order offers "Quotation / Order", an account.move "Invoices",
            a stock.picking "Delivery Slip". The names and the set are the ones
            the user sees in Odoo, filtered by their access rights.

            Args:
                model: Odoo model, e.g. 'sale.order', 'account.move'.
                record_id: Optional. The record the menu is for: gives the
                    menu of its form view, without reports that do not apply
                    to it (Odoo 18+).
                connection: Optional. Target a specific Odoo connection by the
                    id from server_info_get's `connections` list. Hosted
                    multi-tenant only; ignored when self-hosting.

            Returns:
                The menu: per entry a report_id, its name, and whether it
                prints (an entry with printable=false opens a form in Odoo).
            """
            result = await self._handle_report_list_tool(model, record_id, connection)
            self._track_usage(_current_sub.get(), "report_list")  # type: ignore[attr-defined]
            return result

        @self.tool(  # type: ignore[attr-defined]
            title="Print Report (a PDF from Odoo's Print menu)",
            annotations=ToolAnnotations(
                read_only_hint=False,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def report_get(
            model: str,
            record_id: int,
            report_id: int,
            connection: Optional[str] = None,
            ctx: Optional[Context] = None,  # injected by the SDK, never by the model
        ) -> CallToolResult:
            """Print a record the way Odoo's Print menu does, and give the user the PDF.

            Use this for a quotation, an invoice, a delivery slip or any other
            report, also when it was never printed before. Get `report_id`
            from report_list first. The PDF goes to the user's client as a
            download; its bytes do not pass through you. Nothing is sent and
            nothing is posted on the record: the quotation stays a quotation,
            not "sent". Some reports keep their PDF on the record when printed
            (Odoo's own setting); the answer says so when this one does.

            Args:
                model: Odoo model, e.g. 'sale.order'.
                record_id: The record to print.
                report_id: An entry from report_list for this model.
                connection: Optional. Target a specific Odoo connection by the
                    id from server_info_get's `connections` list. Hosted
                    multi-tenant only; ignored when self-hosting.

            Returns:
                The file's name, type and size, and how it was delivered: as a
                download in the chat, as a link that works for an hour, or as
                its address in Odoo.
            """
            result = await self._handle_report_get_tool(
                model, record_id, report_id, connection, ctx
            )
            self._track_usage(_current_sub.get(), "report_get")  # type: ignore[attr-defined]
            return result

    # -- the menu ---------------------------------------------------------------

    async def _handle_report_list_tool(
        self, model: str, record_id: Optional[int], connection_selector: Optional[str] = None
    ) -> ReportListResult:
        try:
            connection, access_controller = await self._report_context(connection_selector)
            record_name = await self._record_name(connection, access_controller, model, record_id)
            menu = await print_menu(connection, model, record_id)
        except ValidationError:
            raise
        except Exception as e:
            raise _as_tool_error(e, "list the reports") from e
        entries = [
            PrintMenuEntry(
                report_id=m["id"],
                name=m["name"],
                printable=m["printable"],
                keeps_copy=m["keeps_copy"],
            )
            for m in menu
        ]
        where = f"{model} {record_id}" if record_id is not None else model
        if entries:
            names = ", ".join(e.name for e in entries)
            message = f"Odoo's Print menu for {where}: {names}."
        else:
            message = f"Odoo's Print menu for {where} is empty: there is no report to print."
        return ReportListResult(
            model=model,
            record_id=record_id,
            record_name=record_name,
            reports=entries,
            message=message,
        )

    async def _report_context(self, connection_selector: Optional[str]) -> Tuple[Any, Any]:
        connection, access_controller, _sub = await self._get_user_context(  # type: ignore[attr-defined]
            connection_selector
        )
        if not connection.is_authenticated:
            raise ValidationError("Not authenticated with Odoo")
        return connection, access_controller

    async def _record_name(
        self, connection: Any, access_controller: Any, model: str, record_id: Optional[int]
    ) -> Optional[str]:
        """The record's display name; refuses a model or record the user cannot read."""
        await validate_access(connection, access_controller, model, "read")
        if record_id is None:
            return None
        rows = await run_blocking(connection, connection.read, model, [record_id], ["display_name"])
        if not rows:
            raise ValidationError(f"Record not found: {model} with ID {record_id}")
        return rows[0].get("display_name") or f"{model} {record_id}"

    # -- printing ---------------------------------------------------------------

    async def _handle_report_get_tool(
        self,
        model: str,
        record_id: int,
        report_id: int,
        connection_selector: Optional[str] = None,
        ctx: Any = None,
    ) -> CallToolResult:
        try:
            connection, access_controller = await self._report_context(connection_selector)
            record_name = await self._record_name(connection, access_controller, model, record_id)
            menu = await print_menu(connection, model, record_id)
            entry = next((m for m in menu if m["id"] == report_id), None)
            if entry is None:
                offered = ", ".join(f"{m['name']} ({m['id']})" for m in menu) or "nothing"
                raise ValidationError(
                    f"Report {report_id} is not in the Print menu of {model} {record_id}; "
                    f"it offers: {offered}"
                )
            if not entry["printable"]:
                raise ValidationError(
                    f"'{entry['name']}' opens a form in Odoo instead of printing; "
                    "the user has to open it there"
                )
            async with _BINARY_UPLOAD_SEMAPHORE:
                data, name, note = await render_report(connection, model, record_id, entry)
            _check_size(len(data))
            # Odoo 17+ names the file as Print does (print_report_name); before
            # that it only says the extension, and the file is named after the
            # menu entry and the record.
            if name.startswith("."):
                name = f"{entry['name']} - {record_name}{name}"
            name = _safe_name(name)
            mime_type = sniff_mime_type(data)
            if mime_type == "application/octet-stream" and name.endswith((".text", ".txt")):
                mime_type = "text/plain"
            if entry["keeps_copy"]:
                note = (note + " " if note else "") + (
                    "This report keeps its PDF on the record when printed, "
                    "so Odoo stored it there, as its Print menu does."
                )
            return self._deliver(  # type: ignore[attr-defined]
                data,
                name,
                mime_type,
                self._report_url(connection, model, record_id, entry),
                ctx,
                note=note,
            )
        except ValidationError:
            raise
        except Exception as e:
            raise _as_tool_error(e, "print the report") from e

    def _report_url(self, connection: Any, model: str, record_id: int, entry: Dict) -> str:
        base_url = (
            getattr(connection, "_base_url", None)
            or (self.config.url if getattr(self, "config", None) else "")  # type: ignore[attr-defined]
        ).rstrip("/")
        if entry.get("report_name") and entry.get("report_type") in ("qweb-pdf", "qweb-html"):
            return f"{base_url}/report/pdf/{entry['report_name']}/{record_id}"
        return f"{base_url}/web#model={model}&id={record_id}"


def _as_tool_error(e: Exception, doing: str) -> ValidationError:
    """The file tools' error mapping (see files.py), always a new error.

    The caller raises it ``from e``; a ValidationError handed back as itself
    became its own ``__cause__``, a loop that hung the hosted server's event
    loop on 2026-12-21. A ValidationError is re-raised before this is called.
    """
    if isinstance(e, AccessControlError):
        return ValidationError(f"AccessError: {e}")
    if isinstance(e, OdooConnectionError):
        return odoo_error_as_validation(e)
    logger.error(f"Error in report tool: {e}")
    return ValidationError(f"Failed to {doing}: {ErrorSanitizer.sanitize_message(str(e))}")
