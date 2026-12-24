"""What a method did to its records, read from Odoo instead of assumed.

A method that returns without an error did not always do what was asked, and
some undo their own work when called twice. So ``method_execute``

- reads the records' own status fields before and after, and names what moved;
- refuses the calls Odoo's screen guards and its API does not: applying a
  stock count that is not set (the list hides Apply then; the method would
  write the stock to 0), posting a vendor bill Odoo itself marks as a
  duplicate, and up to Odoo 16 cancelling what is booked.

Every field is looked up in ``fields_get`` first: an Odoo version or an
installation without it (no Inventory, no ``duplicated_ref_ids`` before 16)
simply has nothing to check. A read that fails never fails the call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError
from ._common import logger

STATUS_FIELDS = ("state", "payment_state", "is_reconciled", "stage_id", "active")
"""Fields Odoo's models keep their progress in; those a model has are compared."""

MODEL_FIELDS = {"stock.quant": ("quantity",)}
"""What a method changes on a model that keeps no status."""

MAX_TRACKED = 50
"""More records than this are not read back."""

MAX_NAMED = 10

_READS = ("read", "search", "fields_", "name_", "get_", "has_", "check_", "default_", "export_")
"""Methods that write nothing by Odoo's naming; no reads are spent on them."""

_NO_STATUS = ("write", "copy", "unlink", "message_", "activity_")
"""Methods whose work does not show in a status field. "Nothing changed" after a
message was posted reads as a failure, and a second try sends it again."""

_CANCEL_FROM_DRAFT = {
    ("account.payment", "action_cancel"): "action_draft",
    ("account.move", "button_cancel"): "button_draft",
}
"""Up to Odoo 16 these only set the state: the invoice of a cancelled payment
stayed paid. The method that undoes the booking first; 17 does that itself."""

_NOT_A_CHARGE = ("line_section", "line_subsection", "line_note")


@dataclass
class Before:
    """The records' status fields as they were before the method ran."""

    fields: List[str] = field(default_factory=list)
    rows: Dict[int, Dict[str, Any]] = field(default_factory=dict)


@dataclass
class After:
    """What the records show once the method ran."""

    note: str = ""
    moved: bool = False
    failed: bool = False


def model_fields(connection: OdooConnectionProtocol, model: str) -> Dict[str, Any]:
    """The model's fields, or {} when they cannot be read."""
    try:
        info = connection.fields_get(model)
    except Exception as e:
        logger.debug("no fields_get for %s: %s", model, e)
        return {}
    return info if isinstance(info, dict) else {}


def read_rows(
    connection: OdooConnectionProtocol, model: str, ids: List[int], fields: List[str]
) -> List[Dict[str, Any]]:
    """Those `fields` of `ids` the model has; [] when they cannot be read."""
    info = model_fields(connection, model)
    names = [name for name in fields if name in info or name == "display_name"]
    if not info or not ids:
        return []
    try:
        rows = connection.read(model, list(ids), names)
    except Exception as e:
        logger.debug("cannot read %s back: %s", model, e)
        return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def money(value: Any, currency: Any) -> str:
    """`1,234.50 EUR`, from an amount and a many2one or a currency's name."""
    name = currency[1] if isinstance(currency, (list, tuple)) and len(currency) > 1 else currency
    amount = f"{float(value or 0):,.2f}"
    return f"{amount} {name}" if name else amount


def label(row: Dict[str, Any]) -> str:
    return str(row.get("display_name") or f"id {row.get('id')}")


def before_method(
    connection: OdooConnectionProtocol,
    model: str,
    method: str,
    ids: Optional[List[int]],
    decision: Optional[Dict[str, Any]],
) -> Before:
    """Refuse what would be done twice, and remember the status fields."""
    if not ids or method.startswith(_READS + _NO_STATUS):
        return Before()
    if (model, method) == ("stock.quant", "action_apply_inventory"):
        _refuse_count_not_set(connection, ids)
    if (model, method) == ("account.move", "action_post"):
        _refuse_duplicate_bill(connection, ids, decision)
    if (model, method) in _CANCEL_FROM_DRAFT:
        _refuse_cancel_of_booked(connection, model, method, ids)
    if len(ids) > MAX_TRACKED:
        return Before()
    info = model_fields(connection, model)
    fields = [n for n in (*MODEL_FIELDS.get(model, ()), *STATUS_FIELDS) if n in info]
    if not fields:
        return Before()
    rows = read_rows(connection, model, ids, ["display_name", *fields])
    return Before(fields, {r["id"]: r for r in rows if "id" in r})


def after_method(
    connection: OdooConnectionProtocol, model: str, method: str, ids: List[int], before: Before
) -> After:
    """What moved, in one sentence, from a second read of the same fields."""
    if not before.rows:
        return After()
    rows = read_rows(connection, model, ids, ["display_name", *before.fields])
    if not rows:
        return After(" The records could not be read back; read them to check.")
    moved, still = [], []
    for row in rows:
        old = before.rows.get(row.get("id", 0), {})
        steps = [
            f"{name} {_shown(old.get(name))} -> {_shown(row.get(name))}"
            for name in before.fields
            if name in old and old.get(name) != row.get(name)
        ]
        if steps:
            moved.append(f"{label(row)}: {', '.join(steps)}")
        else:
            first = before.fields[0]
            still.append(f"{label(row)}: {first} {_shown(row.get(first))}")
    if (model, method) == ("account.move", "action_post"):
        return _posted(connection, rows, bool(moved))
    note = ""
    if moved:
        note += f" {_listed(moved)}."
    if still:
        fields = ", ".join(before.fields)
        note += f" Read back, nothing changed in {fields} of {_listed(still)}."
    return After(note, moved=bool(moved))


def _shown(value: Any) -> str:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return str(value[1])
    return "empty" if value is None or value == "" else str(value)


def _listed(items: List[str]) -> str:
    more = f" and {len(items) - MAX_NAMED} more" if len(items) > MAX_NAMED else ""
    return "; ".join(items[:MAX_NAMED]) + more


def _refuse_count_not_set(connection: OdooConnectionProtocol, ids: List[int]) -> None:
    rows = read_rows(
        connection, "stock.quant", ids, ["display_name", "quantity", "inventory_quantity_set"]
    )
    unset = [r for r in rows if r.get("inventory_quantity_set") is False]
    if not unset:
        return
    names = _listed([f"{label(r)} (id {r.get('id')}): {r.get('quantity')} in stock" for r in unset])
    raise ValidationError(
        f"No count is waiting for {names}. A count that was applied is cleared, so this may "
        "be done already. Nothing was applied: Odoo would have set the stock to 0. For a "
        "new count, write inventory_quantity first."
    )


def _refuse_cancel_of_booked(
    connection: OdooConnectionProtocol, model: str, method: str, ids: List[int]
) -> None:
    rows = read_rows(connection, model, ids, ["display_name", "state"])
    booked = [f"{label(r)} (id {r.get('id')})" for r in rows if r.get("state") == "posted"]
    major = _odoo_major(connection) if booked else None
    if major is None or major > 16:
        return
    raise ValidationError(
        f"Still booked: {_listed(booked)}. Nothing was cancelled: this Odoo version would "
        "leave the payment and its invoice matched, so the invoice would still count it. "
        f"Call {_CANCEL_FROM_DRAFT[(model, method)]} first, then {method}."
    )


def _odoo_major(connection: OdooConnectionProtocol) -> Optional[int]:
    """The major version, None when Odoo does not say."""
    try:
        info = connection.get_server_version() or {}
        return int((info.get("server_version_info") or info.get("version_info"))[0])
    except Exception as e:
        logger.debug("no Odoo version: %s", e)
        return None


def _refuse_duplicate_bill(
    connection: OdooConnectionProtocol, ids: List[int], decision: Optional[Dict[str, Any]]
) -> None:
    """Odoo's own duplicate check, which its screen shows as a banner."""
    unknown = sorted(set(decision or {}) - {"post_duplicate"})
    if unknown:
        raise ValidationError(
            f"Unknown decision field(s) for action_post: {', '.join(unknown)}. "
            "Allowed: post_duplicate. Nothing was posted."
        )
    if (decision or {}).get("post_duplicate") is True:
        return
    moves = read_rows(
        connection,
        "account.move",
        ids,
        ["display_name", "move_type", "state", "duplicated_ref_ids"],
    )
    found = []
    for move in moves:
        if move.get("move_type") not in ("in_invoice", "in_refund") or move.get("state") != "draft":
            continue
        posted = [d for d in _duplicates(connection, move) if d.get("state") == "posted"]
        if posted:
            twins = ", ".join(f"{label(d)} (id {d.get('id')})" for d in posted)
            found.append(f"{label(move)} (id {move.get('id')}) looks like {twins}")
    if found:
        raise ValidationError(
            f"{_listed(found)}: same vendor with the same reference, or the same amount and "
            "date. Nothing was posted. To post it anyway, confirm with the user and call again "
            'with decision={"post_duplicate": true}.'
        )


def _duplicates(connection: OdooConnectionProtocol, move: Dict[str, Any]) -> List[Dict[str, Any]]:
    ids = move.get("duplicated_ref_ids")
    if not isinstance(ids, list) or not ids:
        return []
    return read_rows(connection, "account.move", ids, ["display_name", "state"])


def _posted(connection: OdooConnectionProtocol, rows: List[Dict[str, Any]], moved: bool) -> After:
    """Number, total, tax and what Odoo's screen would have warned about."""
    ids = [r["id"] for r in rows if "id" in r]
    fields = [
        "display_name",
        "state",
        "move_type",
        "amount_total",
        "amount_tax",
        "amount_total_signed",
        "currency_id",
        "company_currency_id",
        "duplicated_ref_ids",
        "invoice_line_ids",
    ]
    moves = read_rows(connection, "account.move", ids, fields) or rows
    draft = [m for m in moves if m.get("state") == "draft"]
    done = [m for m in moves if m.get("state") == "posted"]
    # Each one costs reads of its own, so only those that are named are looked into.
    named = [_one_posted(connection, m) for m in done[:MAX_NAMED]]
    more = f" and {len(done) - MAX_NAMED} more" if len(done) > MAX_NAMED else ""
    note = f" Posted: {'; '.join(named)}{more}." if done else ""
    if draft:
        names = _listed([label(m) for m in draft])
        note += f" Not posted, still draft: {names} (Odoo posts a future date on that date)."
    return After(note, moved=moved, failed=bool(draft) and not done)


def _one_posted(connection: OdooConnectionProtocol, move: Dict[str, Any]) -> str:
    text = label(move)
    if "amount_total" not in move:
        return text
    currency = move.get("currency_id")
    text += f": total {money(move['amount_total'], currency)}"
    if move.get("move_type") == "entry":
        return text
    text += f", tax {money(move.get('amount_tax'), currency)}"
    company = move.get("company_currency_id")
    if isinstance(currency, (list, tuple)) and company and list(currency) != list(company):
        text += f", booked as {money(abs(move.get('amount_total_signed') or 0), company)}"
        if _rates(connection, currency[0]) == 0:
            text += f" ({currency[1]} has no exchange rate in Odoo, so 1 to 1)"
    untaxed = _lines_without_tax(connection, move)
    if untaxed:
        text += f", {untaxed} line{'s' if untaxed > 1 else ''} without a tax"
    twins = _duplicates(connection, move)
    if twins:
        text += f", Odoo sees a possible duplicate: {', '.join(label(t) for t in twins)}"
    return text


def _rates(connection: OdooConnectionProtocol, currency_id: int) -> Optional[int]:
    try:
        count = connection.search_count("res.currency.rate", [["currency_id", "=", currency_id]])
    except Exception:
        return None
    return count if isinstance(count, int) else None


def _lines_without_tax(connection: OdooConnectionProtocol, move: Dict[str, Any]) -> int:
    ids = move.get("invoice_line_ids")
    if not isinstance(ids, list):
        return 0
    lines = read_rows(
        connection, "account.move.line", ids, ["display_type", "tax_ids", "price_subtotal"]
    )
    return sum(
        1
        for line in lines
        if line.get("display_type") not in _NOT_A_CHARGE
        and line.get("tax_ids") == []
        and line.get("price_subtotal")
    )
