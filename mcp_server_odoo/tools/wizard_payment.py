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
    booked: bool = True

    def __str__(self) -> str:
        when = f" on {self.date}" if self.date else ""
        state = "" if self.booked else " (no journal entry)"
        if self.in_process:
            state = " (in process at the bank)"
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
    known = registered_payments(connection, origin_model, origin_ids)
    earlier = known or []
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
    if known is None:
        paid += " Earlier payments could not be checked; look on the invoice for a double one."
    after = registered_payments(connection, origin_model, origin_ids) or []
    if known is not None and len(after) > len(earlier) + 1 and len(origin_ids) == 1:
        paid += f" Another payment was registered at the same moment: {_listed(after)}."
    return {
        "completion_method": "action_create_payments",
        "result": result,
        "message": paid + _left_to_pay(connection, origin_model, origin_ids, after),
    }


# --- What is registered already ----------------------------------------------


def registered_payments(
    connection: OdooConnectionProtocol, model: str, ids: List[int]
) -> Optional[List[Payment]]:
    """The payments on these invoices, booked or still in process. [] when this
    Odoo keeps none of it, None when reading it failed."""
    if model != "account.move" or not ids:
        return []
    fields = ["invoice_payments_widget", "matched_payment_ids", "currency_id"]
    rows = read_rows(connection, "account.move", ids, fields)
    if not rows and model_fields(connection, "account.move"):
        return None
    found: Dict[int, Payment] = {}
    for part in (p for row in rows for p in _booked(row)):
        # One payment on two instalments, or on two invoices, is two lines here.
        if part.id in found:
            found[part.id].amount = round(found[part.id].amount + part.amount, 2)
        else:
            found[part.id] = part
    linked: Dict[int, List[int]] = {}
    for row in rows:
        matched = row.get("matched_payment_ids")
        for payment_id in matched if isinstance(matched, list) else []:
            linked.setdefault(payment_id, []).append(row["id"])
    unbooked = _unbooked(connection, linked)
    if unbooked is None:
        return None
    for payment in unbooked:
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


def _unbooked(
    connection: OdooConnectionProtocol, linked: Dict[int, List[int]]
) -> Optional[List[Payment]]:
    """Those of the linked payments without a journal entry. While they wait for
    the bank the invoice does not count them. The state is then ``in_process``
    on Odoo 18 and 19 and ``paid`` on 20. The next state (``paid``, on 20
    ``reconciled``) is also what the button Validate on the payment sets, and
    then the open amount is still as it was; so it is asked about too."""
    if not linked:
        return []
    state = model_fields(connection, "account.payment").get("state")
    options = state.get("selection") if isinstance(state, dict) else None
    names = [o[0] for o in options or [] if isinstance(o, (list, tuple)) and o]
    waiting, settled = ("paid", "reconciled") if "reconciled" in names else ("in_process", "paid")
    rows = read_rows(
        connection,
        "account.payment",
        list(linked),
        ["display_name", "amount", "currency_id", "date", "state", "move_id", "invoice_ids"],
    )
    if not rows:
        return None
    out = []
    for row in rows:
        if row.get("state") not in (waiting, settled) or row.get("move_id"):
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
                row.get("state") == waiting,
                list(moves),
                False,
            )
        )
    return out


def _listed(payments: List[Payment]) -> str:
    return "; ".join(str(p) for p in payments)


# --- Refusals ----------------------------------------------------------------


def _read_wizard(connection: OdooConnectionProtocol, wiz_id: int) -> Dict[str, Any]:
    fields = [
        "payment_difference",
        "currency_id",
        "amount",
        "payment_date",
        "source_amount_currency",
        "source_currency_id",
    ]
    try:
        rows = connection.read("account.payment.register", [wiz_id], fields)
    except Exception:
        return {}
    return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else {}


def _open_amount(wizard: Dict[str, Any]) -> float:
    """All that is open on the invoices, later instalments included. 0 when the
    wizard does not say, or says it in another currency than the payment's."""
    if wizard.get("source_currency_id") != wizard.get("currency_id"):
        return 0.0
    return float(wizard.get("source_amount_currency") or 0)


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
    # Without an amount a payment plan offers its next instalment, so the same
    # call again would pay that one too. The last one is all that is open.
    next_one = (
        amount is None
        and any(p.date == day for p in earlier)
        and (
            float(wizard.get("amount") or 0) < _open_amount(wizard) - _CENT
            or _has_instalments(connection, ids)
        )
    )
    suspects = [
        p
        for p in earlier
        if not p.booked
        or (p.date == day and next_one)
        or (p.date == day and amount is not None and abs(p.amount - float(amount)) < _CENT)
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
        f"To register another payment on top, confirm with the user and add paid_before: {total}."
    )


def _has_instalments(connection: OdooConnectionProtocol, ids: List[int]) -> bool:
    """True when an invoice has more than one due date."""
    domain = [["move_id", "in", ids], ["display_type", "=", "payment_term"]]
    try:
        count = connection.search_count("account.move.line", domain)
    except Exception:
        return False
    return isinstance(count, int) and count > len(ids)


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
    full = _open_amount(wizard)
    if waiting and full and float(amount) < _CENT:
        # Odoo 20 takes what is in process off its default, so on a payment plan
        # or a paid invoice it offers 0.00, and would register that every time.
        left = money(max(0.0, full - waiting), currency)
        raise ValidationError(
            f"{_record_names(connection, model, ids)}: {left} open besides the payments in "
            "process, and Odoo offers to pay 0.00. Nothing was paid. To pay more, add an amount."
        )
    if waiting and full:
        # With a payment plan the difference is only about the next instalment.
        difference = full - float(amount)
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
