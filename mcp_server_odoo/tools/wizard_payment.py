"""Odoo's register-payment wizard, with the checks its form shows a person.

Two ways an API call paid an invoice twice or too much:

- An amount above what is open is booked and kept as credit without a word.
- From Odoo 18 a payment without an outstanding account makes no journal entry
  until the bank confirms it. The invoice's open amount stays as it was, so the
  same call paid again, and after a timeout "read the record" showed nothing.
  Odoo's form warns: "There are payments in progress. Make sure you don't pay
  twice." The payments are on ``account.move.matched_payment_ids``.

A second payment can be meant. It then names what was registered before
(``paid_before``): repeating that call too is refused, because by then more is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError
from .method_outcome import model_fields, money, read_rows
from .wizard_outcome import confirm_payments

_CENT = 0.005


@dataclass
class Payment:
    """One payment already registered on the invoices."""

    id: Any
    name: str
    amount: float
    currency: str
    date: str
    in_process: bool
    moves: List[int] = field(default_factory=list)

    def __str__(self) -> str:
        when = f" on {self.date}" if self.date else ""
        state = " (in process at the bank)" if self.in_process else ""
        return f"{self.name}: {money(self.amount, self.currency)}{when}{state}"


def apply_register_payment(
    connection: OdooConnectionProtocol,
    ctx: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    """Create Odoo's wizard, run the checks on it, let it create the payment."""
    vals = {k: v for k, v in data.items() if v is not None}
    overpay = vals.pop("overpay", False)
    paid_before = vals.pop("paid_before", None)
    earlier = registered_payments(connection, origin_model, origin_ids)
    wiz_id = connection.create("account.payment.register", vals, context=ctx)
    wizard: Dict[str, Any] = {}
    if "amount" in vals or earlier:
        wizard = _read_wizard(connection, wiz_id)
    amount = vals.get("amount")
    _refuse_paid_before(connection, origin_model, origin_ids, earlier, wizard, amount, paid_before)
    extra, currency = _check_overpayment(
        connection, wizard, origin_model, origin_ids, amount, overpay, earlier
    )
    # Pass ctx to the completion call too: action_create_payments reads the
    # wizard's own fields so it works without it, but a wizard completion can
    # read env.context (as stock's backorder process() does), so keep the
    # context consistent across create + complete.
    result = connection.call_method(
        "account.payment.register", "action_create_payments", ids=[wiz_id], context=ctx
    )
    paid = (
        "Payment registered."
        if amount is None
        else f"Payment of {money(amount, currency)} registered."
    )
    paid += confirm_payments(connection, result)
    if extra > 0:
        paid += f" That is {money(extra, currency)} more than was open; it stays as credit."
    after = registered_payments(connection, origin_model, origin_ids)
    if len(after) > len(earlier) + 1 and len(origin_ids) == 1:
        paid += f" Another payment was registered at the same moment: {_listed(after)}."
    return {
        "completion_method": "action_create_payments",
        "result": result,
        "message": paid + _left_to_pay(connection, origin_model, origin_ids, after),
    }


# --- What is registered already ----------------------------------------------


def registered_payments(
    connection: OdooConnectionProtocol, model: str, ids: List[int]
) -> List[Payment]:
    """The payments on these invoices, booked or still in process. [] when this
    Odoo does not say."""
    if model != "account.move" or not ids:
        return []
    fields = ["invoice_payments_widget", "matched_payment_ids", "currency_id"]
    rows = read_rows(connection, "account.move", ids, fields)
    found = {p.id: p for row in rows for p in _booked(row)}
    linked: Dict[int, List[int]] = {}
    for row in rows:
        matched = row.get("matched_payment_ids")
        for payment_id in matched if isinstance(matched, list) else []:
            linked.setdefault(payment_id, []).append(row["id"])
    for payment in _in_process(connection, linked):
        found.setdefault(payment.id, payment)
    return list(found.values())


def _booked(row: Dict[str, Any]) -> List[Payment]:
    """Payments with a journal entry, from the "Paid on ..." lines of the
    invoice: JSON text on Odoo 14 and 15, an object from 16 on."""
    widget = row.get("invoice_payments_widget")
    if isinstance(widget, str):
        try:
            widget = json.loads(widget)
        except ValueError:
            return []
    content = widget.get("content") if isinstance(widget, dict) else None
    currency = row.get("currency_id")
    name = currency[1] if isinstance(currency, (list, tuple)) and len(currency) > 1 else ""
    return [
        Payment(
            line["account_payment_id"],
            str(line.get("ref") or line.get("name") or f"id {line['account_payment_id']}"),
            float(line.get("amount") or 0),
            name,
            str(line.get("date") or ""),
            False,
            [row["id"]],
        )
        for line in (content if isinstance(content, list) else [])
        if isinstance(line, dict) and line.get("account_payment_id")
    ]


def _in_process(connection: OdooConnectionProtocol, linked: Dict[int, List[int]]) -> List[Payment]:
    """Those of the linked payments that wait for the bank: no journal entry,
    so the invoice does not count them yet. The state is called ``in_process``
    on Odoo 18 and 19 and ``paid`` on 20, where a settled one is ``reconciled``."""
    if not linked:
        return []
    state = model_fields(connection, "account.payment").get("state")
    options = state.get("selection") if isinstance(state, dict) else None
    names = [o[0] for o in options or [] if isinstance(o, (list, tuple)) and o]
    waiting = "paid" if "reconciled" in names else "in_process"
    rows = read_rows(
        connection,
        "account.payment",
        list(linked),
        ["display_name", "amount", "currency_id", "date", "state", "move_id", "invoice_ids"],
    )
    out = []
    for row in rows:
        if row.get("state") != waiting or row.get("move_id"):
            continue
        currency = row.get("currency_id")
        name = currency[1] if isinstance(currency, (list, tuple)) and len(currency) > 1 else ""
        moves = row.get("invoice_ids") or linked.get(row["id"], [])
        out.append(
            Payment(
                row["id"],
                str(row.get("display_name") or f"id {row['id']}"),
                float(row.get("amount") or 0),
                name,
                str(row.get("date") or ""),
                True,
                list(moves),
            )
        )
    return out


def _listed(payments: List[Payment]) -> str:
    return "; ".join(str(p) for p in payments)


# --- Refusals ----------------------------------------------------------------


def _read_wizard(connection: OdooConnectionProtocol, wiz_id: int) -> Dict[str, Any]:
    fields = ["payment_difference", "currency_id", "amount", "payment_date"]
    try:
        rows = connection.read("account.payment.register", [wiz_id], fields)
    except Exception:
        return {}
    return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}


def _refuse_paid_before(
    connection: OdooConnectionProtocol,
    model: str,
    ids: List[int],
    earlier: List[Payment],
    wizard: Dict[str, Any],
    amount: Optional[float],
    paid_before: Optional[float],
) -> None:
    """Ask before paying on top of a payment that may be this very one: one the
    bank has not confirmed, or the same amount on the same day."""
    day = str(wizard.get("payment_date") or "")
    suspects = [
        p
        for p in earlier
        if p.in_process
        or (amount is not None and abs(p.amount - float(amount)) < _CENT and p.date == day)
    ]
    if not suspects and paid_before is None:
        return
    total = round(sum(p.amount for p in earlier), 2)
    if paid_before is not None and abs(total - float(paid_before)) < _CENT:
        return
    names = _record_names(connection, model, ids)
    have = "has" if len(ids) == 1 else "have"
    if not earlier:
        raise ValidationError(
            f"{names} {have} no payment registered yet, not {paid_before}. Nothing was paid. "
            "Leave out paid_before."
        )
    raise ValidationError(
        f"{names} {have} payments registered already: {_listed(earlier)}. Nothing was paid. "
        f"To register another payment on top, add paid_before: {total}."
    )


def _check_overpayment(
    connection: OdooConnectionProtocol,
    wizard: Dict[str, Any],
    model: str,
    ids: List[int],
    amount: Optional[float],
    overpay: bool,
    earlier: List[Payment],
) -> Tuple[float, str]:
    """Refuse an amount above what is open, unless asked for.

    Odoo books any amount and keeps the rest as credit, so a misread amount
    (a decimal separator, a digit too many) moved money and the answer read
    as a clean full payment. The wizard is asked, not the invoices: its
    ``payment_difference`` is what is open minus the amount, both in the
    payment's currency (the journal's), converted at the payment date the
    way Odoo's own form does it. Adding up ``amount_residual`` compared a
    payment in one currency with invoices in another. Payments in process are
    not in it, so they are taken off here when in the same currency.

    Returns ``(extra, currency)``: the amount paid above what was open (0 when
    not above it, or when the wizard cannot say) and the payment's currency.
    """
    currency_field = wizard.get("currency_id")
    currency = (
        str(currency_field[1])
        if isinstance(currency_field, (list, tuple)) and len(currency_field) > 1
        else ""
    )
    waiting = sum(p.amount for p in earlier if p.in_process and p.currency == currency)
    difference = wizard.get("payment_difference")
    if amount is None and waiting:
        amount = wizard.get("amount")  # Odoo's default: all that is not booked
    if amount is None or not isinstance(difference, (int, float)):
        return 0.0, currency
    extra = round(waiting - float(difference), 2)
    if extra <= 0:
        return 0.0, currency
    if not overpay:
        open_amount = max(0.0, round(float(amount) - extra, 2))
        names = _record_names(connection, model, ids)
        verb = "has" if len(ids) == 1 else "have"
        raise ValidationError(
            f"{names} {verb} {money(open_amount, currency)} open; the amount is "
            f"{money(float(amount), currency)}. Nothing was paid. "
            "To keep the difference as credit, add overpay: true."
        )
    return extra, currency


def _record_names(connection: OdooConnectionProtocol, model: str, ids: List[int]) -> str:
    """The invoices' numbers for a refusal, or "These records" when unreadable."""
    try:
        rows = connection.read(model, ids, ["display_name"])
    except Exception:
        rows = None
    if isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows):
        return ", ".join(str(r.get("display_name") or r.get("id")) for r in rows)
    return "These records"


# --- What is left ------------------------------------------------------------


def _left_to_pay(
    connection: OdooConnectionProtocol, model: str, ids: List[int], payments: List[Payment]
) -> str:
    """What is still open on the paid invoices once the payments in process are
    through. Empty when it cannot be read: the payment itself is already done."""
    if model != "account.move" or not ids:
        return ""
    try:
        moves = connection.read(model, ids, ["name", "amount_residual", "currency_id"])
    except Exception:
        return ""
    if not isinstance(moves, list):
        return ""
    parts = [_left_on(move, payments) for move in moves if isinstance(move, dict)]
    return f" Left to pay: {', '.join(parts)}." if parts else ""


def _left_on(move: Dict[str, Any], payments: List[Payment]) -> str:
    # In the invoice's own currency, which is not the payment's when the
    # journal is in another one (USD invoice, EUR bank: "900.00 EUR paid,
    # 500.0 left" read as EUR left).
    name = move.get("name") or move.get("id")
    residual, cur = move.get("amount_residual"), move.get("currency_id")
    if not isinstance(residual, (int, float)) or not isinstance(cur, (list, tuple)):
        return f"{name}: {residual}"
    if len(cur) < 2:
        return f"{name}: {residual}"
    currency = str(cur[1])
    waiting = [p for p in payments if p.in_process and move.get("id") in p.moves]
    if not waiting:
        return f"{name}: {money(residual, currency)}"
    if any(len(p.moves) > 1 or p.currency != currency for p in waiting):
        return (
            f"{name}: {money(residual, currency)} minus what the payments in process "
            f"({_listed(waiting)}) cover"
        )
    held = sum(p.amount for p in waiting)
    return (
        f"{name}: {money(max(0.0, residual - held), currency)} "
        f"({money(held, currency)} in process until the bank confirms)"
    )
