# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Pantalytics B.V.
"""Render one Print menu entry through a throw-away mail template.

Odoo has no public RPC method that renders a report, and its ``/report``
routes take a browser session, never an API key (ADR 0006). A mail template
with the report attached renders it as a file, so this makes one holding only
that report, reads the file and deletes the template again:

- Odoo 17 and later: a ``mail.compose.message`` on the template computes
  ``attachment_ids``, which renders the report into an ``ir.attachment``
  linked to no record. Nothing is sent or posted; that attachment is deleted
  once read, and the wizard is transient (Odoo vacuums it).
- Odoo 14-16: ``mail.template.generate_email`` returns the rendered report as
  base64 and creates nothing.

Which one is asked of the Odoo (``report_template_ids`` from 17,
``report_template`` before), not guessed from its version.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Dict, Tuple

from ..error_handling import ValidationError
from ..exceptions import OdooExecutionError
from ._common import logger, run_blocking
from .files import _decode, attachment_content_field

HELPER_TEMPLATE_NAME = "MCP print helper (temporary)"
"""Name of the template report_print makes, so one left behind explains itself."""

_COMPOSER = "mail.compose.message"


async def render_report(
    connection: Any, model: str, record_id: int, entry: Dict[str, Any]
) -> Tuple[bytes, str, str]:
    """(bytes, file name, a note) for one Print menu entry.

    The name is Odoo's own, or only its extension (".pdf") on 14-16."""
    try:
        template_fields = await run_blocking(connection, connection.fields_get, "mail.template")
    except OdooExecutionError as e:
        raise ValidationError(
            "Printing needs Odoo's mail module (Discuss), which this Odoo does not have"
        ) from e
    if "report_template_ids" in template_fields:
        report_field, report_value = "report_template_ids", [[6, 0, [entry["id"]]]]
        domain_value: Any = ["report_template_ids", "in", [entry["id"]]]
    elif "report_template" in template_fields:
        report_field, report_value = "report_template", entry["id"]
        domain_value = ["report_template", "=", entry["id"]]
    else:
        raise ValidationError("This Odoo's mail.template cannot hold a report")

    may_delete = await run_blocking(
        connection, connection.check_access_rights, "mail.template", "unlink"
    )
    template_id = None
    if not may_delete:
        # Odoo 14 lets an ordinary user make a template but not delete it:
        # keep one helper per report then, rather than one per print.
        found = await run_blocking(
            connection,
            connection.search,
            "mail.template",
            [["name", "=", HELPER_TEMPLATE_NAME], ["model", "=", model], domain_value],
            limit=1,
        )
        template_id = found[0] if found else None
    if template_id is None:
        template_id = await run_blocking(
            connection,
            connection.create,
            "mail.template",
            {"name": HELPER_TEMPLATE_NAME, report_field: report_value},
            context={"default_model": model},
        )
    note = ""
    try:
        if report_field == "report_template_ids":
            data, name = await _render_with_composer(connection, model, record_id, template_id)
        else:
            data, name = await _render_with_generate_email(connection, record_id, template_id)
    finally:
        if may_delete:
            try:
                await run_blocking(connection, connection.unlink, "mail.template", [template_id])
            except Exception as e:  # the PDF is still good; say what stayed behind
                logger.warning(f"Could not delete helper template {template_id}: {e}")
                note = f"The helper template '{HELPER_TEMPLATE_NAME}' could not be deleted."
        else:
            note = (
                f"This Odoo user may not delete mail templates, so the helper template "
                f"'{HELPER_TEMPLATE_NAME}' stays under Email Templates and is reused."
            )
    return data, name, note


async def _render_with_composer(
    connection: Any, model: str, record_id: int, template_id: int
) -> Tuple[bytes, str]:
    """Odoo 17+: the composer renders the template's report into a loose attachment."""
    composer_id = await run_blocking(
        connection,
        connection.create,
        _COMPOSER,
        {
            "template_id": template_id,
            "model": model,
            "res_ids": str([record_id]),
            "composition_mode": "comment",
        },
    )
    rows = await run_blocking(
        connection, connection.read, _COMPOSER, [composer_id], ["attachment_ids"]
    )
    attachment_ids = rows[0].get("attachment_ids") or [] if rows else []
    content = await attachment_content_field(connection)
    attachments = await run_blocking(
        connection,
        connection.read,
        "ir.attachment",
        attachment_ids,
        ["name", "res_model", "res_id", content],
    )
    # Only what the render made: not linked to any record. Odoo's own
    # hooks (account_edi) may add the record's existing files; those stay.
    loose = sorted(
        (a for a in attachments if a.get("res_model") == _COMPOSER and not a.get("res_id")),
        key=lambda a: a["id"],
    )
    try:
        if not loose:
            raise ValidationError("Odoo rendered no file for this report")
        return _decode(loose[0].get(content)), loose[0].get("name") or ".pdf"
    finally:
        if loose:
            try:
                await run_blocking(
                    connection, connection.unlink, "ir.attachment", [a["id"] for a in loose]
                )
            except Exception as e:
                logger.warning(f"Could not delete the rendered report attachment: {e}")


async def _render_with_generate_email(
    connection: Any, record_id: int, template_id: int
) -> Tuple[bytes, str]:
    """Odoo 14-16: ``generate_email`` returns the report as base64, creating nothing.

    Its file name is ``report.<technical name>.<ext>``, since the template
    has no ``report_name``, so only the extension is passed on.
    """
    values = await run_blocking(
        connection,
        connection.call_method,
        "mail.template",
        "generate_email",
        ids=[template_id],
        res_ids=record_id,
        fields=["subject"],
    )
    attachments = (values or {}).get("attachments") or []
    if not attachments:
        raise ValidationError("Odoo rendered no file for this report")
    odoo_name, b64 = attachments[0][0], attachments[0][1]
    try:
        data = base64.b64decode(b64, validate=False)
    except (binascii.Error, ValueError, TypeError) as e:
        raise ValidationError(f"Odoo returned content that is not base64: {e}") from e
    if not data:
        raise ValidationError("The report is empty: Odoo rendered nothing")
    extension = str(odoo_name or "").rsplit(".", 1)[-1] if "." in str(odoo_name or "") else "pdf"
    return data, f".{extension}"
