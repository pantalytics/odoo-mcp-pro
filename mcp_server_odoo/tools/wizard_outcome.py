"""Read back what a completed wizard changed, instead of trusting its return value.

Odoo's completion methods can return True and do nothing (for example the
backorder wizard's `process()` without its context). Each function here reads
the records the wizard was about, returns a sentence naming what changed, and
raises when nothing did. When the records cannot be read, it says so: the wizard
has already run by then, so a failed read must not look like a failed call.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError

_UNREADABLE = " The result could not be read back; read the record to check it."


def _read_back(
    connection: OdooConnectionProtocol, model: str, domain: List[Any], fields: List[str]
) -> Optional[List[Dict[str, Any]]]:
    """The matching rows, or None when they cannot be read."""
    try:
        rows = connection.search_read(model, domain, fields)
    except Exception:
        return None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def _label(row: Dict[str, Any]) -> str:
    """`NAME (id 7)`; a draft without a number yet is only `id 7`."""
    name = row.get("name")
    return f"{name} (id {row.get('id')})" if name and name != "/" else f"id {row.get('id')}"


def confirm_state(
    connection: OdooConnectionProtocol, model: str, ids: List[int], expected: str, done: str
) -> str:
    """Check that every record reached `expected`; `done` is the sentence for success."""
    rows = _read_back(connection, model, [["id", "in", ids]], ["name", "state"]) if ids else None
    if not rows:
        return done + _UNREADABLE
    behind = [row for row in rows if row.get("state") != expected]
    if not behind:
        return f"{done} Now {expected}: {', '.join(_label(row) for row in rows)}."
    still = ", ".join(f"{_label(row)} is '{row.get('state')}'" for row in behind)
    reached = [_label(row) for row in rows if row.get("state") == expected]
    if reached:
        raise ValidationError(
            f"Odoo completed the wizard only in part. Now {expected}: {', '.join(reached)}. "
            f"Not changed to {expected}: {still}. Do not repeat the call for the first ones."
        )
    raise ValidationError(
        f"Odoo ran the wizard without an error, but nothing reached '{expected}': {still}."
    )


def backorders_of(connection: OdooConnectionProtocol, picking_ids: List[int]) -> str:
    """Names the backorders of the validated pickings, or says there is none."""
    rows = _read_back(
        connection, "stock.picking", [["backorder_id", "in", picking_ids]], ["name", "state"]
    )
    if rows is None:
        return " The backorder could not be read back."
    if not rows:
        return " Odoo shows no backorder for it."
    return f" Backorder: {', '.join(_label(row) for row in rows)}."


def confirm_payments(connection: OdooConnectionProtocol, result: Any) -> str:
    """Names the payments from the action `action_create_payments` returns."""
    ids = _action_ids(result)
    if ids is None:
        return " Odoo did not say which payment it created; read the invoice to check it."
    rows = _read_back(connection, "account.payment", [["id", "in", ids]], ["name", "state"])
    if rows is None:
        return f" Payment id: {', '.join(map(str, ids))}."
    if not rows:
        raise ValidationError(
            "Odoo ran the payment wizard without an error, but created no payment."
        )
    listed = ", ".join(f"{_label(row)}, state '{row.get('state')}'" for row in rows)
    return f" Payment: {listed}."


def _action_ids(result: Any) -> Optional[List[int]]:
    """The ids an action opens: `res_id` for one record, an `id in` domain for more."""
    if not isinstance(result, dict) or result.get("res_model") != "account.payment":
        return None
    if result.get("res_id"):
        return [result["res_id"]]
    domain = result.get("domain")
    for leaf in domain if isinstance(domain, list) else []:
        if isinstance(leaf, (list, tuple)) and len(leaf) == 3 and list(leaf[:2]) == ["id", "in"]:
            return list(leaf[2])
    return None


def credit_note_ids(connection: OdooConnectionProtocol, move_ids: List[int]) -> Optional[List[int]]:
    """Reversals the moves already have, read before the wizard runs."""
    rows = _reversals(connection, move_ids)
    return None if rows is None else [row["id"] for row in rows]


def confirm_credit_note(
    connection: OdooConnectionProtocol, move_ids: List[int], before: Optional[List[int]]
) -> str:
    """Names the reversals that were not there before the wizard ran."""
    rows = _reversals(connection, move_ids)
    if rows is None or before is None:
        return "Credit note created." + _UNREADABLE
    new = [row for row in rows if row["id"] not in before]
    if not new:
        raise ValidationError(
            "Odoo ran the credit note wizard without an error, but the invoice has no new credit note."
        )
    listed = ", ".join(f"{_label(row)}, state '{row.get('state')}'" for row in new)
    return f"Credit note created: {listed}."


def _reversals(
    connection: OdooConnectionProtocol, move_ids: List[int]
) -> Optional[List[Dict[str, Any]]]:
    if not move_ids:
        return None
    rows = _read_back(
        connection, "account.move", [["reversed_entry_id", "in", move_ids]], ["name", "state"]
    )
    return None if rows is None or any("id" not in row for row in rows) else rows
