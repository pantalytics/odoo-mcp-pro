# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Pantalytics B.V.
"""Odoo's Print menu for a model or a record, as the web client builds it.

Used by report_list and report_print (tools/reports.py); ADR 0006.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..exceptions import OdooExecutionError
from ..version_detect import _parse_major
from ._common import logger, run_blocking


async def print_menu(connection: Any, model: str, record_id: Optional[int]) -> List[Dict[str, Any]]:
    """The Print menu: what the web client shows under the gear icon.

    The web client asks ``ir.actions.actions.get_bindings`` (groups
    already applied) and, from Odoo 18, drops a report whose domain does
    not match the record with ``get_valid_action_reports``. Both are
    public. Up to Odoo 15 ``get_bindings`` answers with a ``defaultdict``,
    which XML-RPC cannot marshal (16 made it a ``frozendict``), so there
    the same set is read from ``ir.actions.report`` and the groups are
    applied here.
    """
    major = await _odoo_major(connection)
    menu: Optional[List[Dict[str, Any]]] = None
    if major is None or major >= 16:
        try:
            bindings = await run_blocking(
                connection,
                connection.call_method,
                "ir.actions.actions",
                "get_bindings",
                model_name=model,
            )
            menu = [dict(b) for b in (bindings or {}).get("report", [])]
        except OdooExecutionError as e:
            logger.info(f"get_bindings refused ({e}); reading ir.actions.report instead")
    if menu is None:
        menu = await _report_bindings_from_reports(connection, model)

    view = "form" if record_id is not None else "list"
    menu = [m for m in menu if view in (m.get("binding_view_types") or view).split(",")]
    details = await _report_details(connection, [m["id"] for m in menu])
    if record_id is not None and details and (major is None or major >= 18):
        valid = await _valid_reports(connection, list(details), model, record_id)
        if valid is not None:
            menu = [m for m in menu if m["id"] not in details or m["id"] in valid]
    for m in menu:
        detail = details.get(m["id"])
        # A window action can be bound to the Print menu too (stock's
        # "Labels" opens a wizard); it is not an ir.actions.report.
        m["printable"] = detail is not None or not details
        m["keeps_copy"] = bool(detail and detail.get("attachment"))
        m["report_name"] = detail.get("report_name") if detail else None
        m["report_type"] = detail.get("report_type") if detail else None
    return menu


async def _odoo_major(connection: Any) -> Optional[int]:
    """The Odoo's major version, or None when it does not say.

    Asked so that no call is made that is known to fail on that version: a
    fault is logged as an error by the connection, and an error log is an
    alert in the hosted service.
    """
    info = await run_blocking(connection, connection.get_server_version) or {}
    svi = info.get("server_version_info") or info.get("version_info") or []
    try:
        return _parse_major(svi[0]) if svi else None
    except ValueError:
        return None


async def _report_bindings_from_reports(connection: Any, model: str) -> List[Dict[str, Any]]:
    fields_info = await run_blocking(connection, connection.fields_get, "ir.actions.report")
    groups_field = "group_ids" if "group_ids" in (fields_info or {}) else "groups_id"
    rows = await run_blocking(
        connection,
        connection.search_read,
        "ir.actions.report",
        [
            ["model", "=", model],
            ["binding_model_id", "!=", False],
            ["binding_type", "=", "report"],
        ],
        ["name", "binding_view_types", groups_field],
        order="id",
    )
    users = await run_blocking(
        connection, connection.read, "res.users", [connection.uid], [groups_field]
    )
    mine = set(users[0].get(groups_field) or []) if users else set()
    return [r for r in rows if not r.get(groups_field) or mine & set(r[groups_field])]


async def _report_details(connection: Any, ids: List[int]) -> Dict[int, Dict[str, Any]]:
    """Report fields by id; empty when this user may not read reports."""
    if not ids:
        return {}
    try:
        rows = await run_blocking(
            connection,
            connection.search_read,
            "ir.actions.report",
            [["id", "in", ids]],
            ["report_name", "report_type", "attachment"],
        )
    except OdooExecutionError as e:
        logger.info(f"ir.actions.report is not readable here: {e}")
        return {}
    return {r["id"]: r for r in rows}


async def _valid_reports(
    connection: Any, ids: List[int], model: str, record_id: int
) -> Optional[set]:
    """Odoo 18+: the reports whose domain matches the record; None if it cannot say."""
    try:
        valid = await run_blocking(
            connection,
            connection.call_method,
            "ir.actions.report",
            "get_valid_action_reports",
            ids=ids,
            model=model,
            record_ids=[record_id],
        )
    except OdooExecutionError:
        return None
    return set(valid or [])
