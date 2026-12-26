"""Drive Odoo wizards that business methods return, in three modes.

When a standard method (e.g. stock.picking.button_validate) returns an Odoo
wizard action instead of completing, we finish it with Odoo's OWN wizard:
create the transient model with the right context, then call its completion
method. None of Odoo's logic is reimplemented here.

Two-step and stateless: the caller either supplies the decision as a parameter
(we complete the wizard) or omits it (we return the available fields so the
caller re-calls with `decision`). This mirrors the MCP 2026-07-28 stateless
elicitation shape (InputRequiredResult / inputResponses); see
docs/adr/0002-stateful-sessions-and-elicitation.md. This module owns the
per-wizard schema and apply logic; the orchestration lives in methods.py.

Validated against live Odoo 17, 18 and 19 (the "top 5" business actions and
their Odoo-standard undo): sales confirm/cancel, invoice post/reset-or-reverse,
register/cancel payment, purchase confirm/cancel, delivery validate/return.
Cross-version notes captured in the apply functions (e.g. sale.order.cancel is
a wizard on 17/18 but a direct action on 19; account.move.reversal returns its
context as an unevaluated string).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError
from .method_outcome import read_rows
from .wizard_outcome import (
    backorders_of,
    confirm_credit_note,
    confirm_state,
    credit_note_ids,
)
from .wizard_payment import apply_register_payment

# --- Per-wizard decision schemas (primitive fields only, per the MCP
#     elicitation spec: no nested objects or arrays of objects). ---


class _Decision(BaseModel):
    """Base for the decision schemas. Unknown keys are refused, never dropped:
    a dropped `amount_to_pay` pays the full residual and reports success."""

    model_config = ConfigDict(extra="forbid")


class BackorderDecision(_Decision):
    """Follow-up for stock.backorder.confirmation."""

    create_backorder: bool = Field(
        description=(
            "Create a backorder for the unshipped quantity? Yes keeps the "
            "remaining items to deliver later; no cancels the backorder."
        ),
    )
    send_sms: Optional[bool] = Field(
        default=None,
        description=(
            "Only when Odoo also asks it: text customers on delivery (paid SMS "
            "credits)? No switches this off for the company."
        ),
    )


class SmsDecision(_Decision):
    """Follow-up for confirm.stock.sms, which Odoo opens once per company on the
    first delivery to a customer with a phone number."""

    send_sms: bool = Field(
        description=(
            "Text customers on delivery (paid SMS credits)? No switches this off for the company."
        ),
    )


class RegisterPaymentDecision(_Decision):
    """Follow-up for account.payment.register. All optional: omit to take
    Odoo's computed defaults (full residual, today, default journal)."""

    journal_id: Optional[int] = Field(
        default=None, description="Payment journal id (e.g. Bank). Omit for Odoo's default."
    )
    amount: Optional[float] = Field(
        default=None, description="Amount to register. Omit to pay the full residual."
    )
    payment_date: Optional[str] = Field(
        default=None, description="Payment date as YYYY-MM-DD. Omit for today."
    )
    communication: Optional[str] = Field(
        default=None, description="Memo on the payment. Omit for Odoo's default."
    )
    overpay: Optional[bool] = Field(
        default=None,
        description=(
            "Set true only to register more than is still open; the difference stays as credit."
        ),
    )
    paid_before: Optional[float] = Field(
        default=None,
        description=(
            "Only for another payment on top of earlier ones: the total already "
            "registered on these invoices."
        ),
    )


class CancelOrderDecision(_Decision):
    """Follow-up for sale.order.cancel. No fields: providing a decision (even an
    empty {}) confirms the cancellation. On Odoo 17/18, cancelling a confirmed
    sales order opens this confirmation wizard; on 19 action_cancel cancels
    directly with no wizard, so this handler only ever runs on 17/18."""


class ReverseMovesDecision(_Decision):
    """Follow-up for account.move.reversal (the credit-note / reversal of a
    posted move). All optional: omit to take Odoo's defaults."""

    reason: Optional[str] = Field(default=None, description="Reason shown on the credit note.")
    date: Optional[str] = Field(
        default=None, description="Reversal date as YYYY-MM-DD. Omit for today."
    )
    journal_id: Optional[int] = Field(
        default=None, description="Journal for the credit note. Omit for the move's own journal."
    )
    credit_notes_before: Optional[int] = Field(
        default=None,
        description="Only for another credit note: how many this invoice already has.",
    )


# --- Apply functions: create the wizard, call its completion method. ---


def _build_context(
    action: Dict[str, Any], origin_model: str, origin_ids: List[int]
) -> Dict[str, Any]:
    """Context for the wizard create.

    Starts from the action's OWN context and never overwrites it. Odoo sets the
    active_model / active_ids pairing itself: account.move.action_register_payment
    delegates to the move LINES, so its action carries
    active_model='account.move.line' with line ids -- overwriting active_ids with
    the move ids (our origin_ids) would make the wizard browse the wrong records.
    We only fill active_model / active_ids as a fallback for the rarer case where
    the action context omits them; then origin_model + origin_ids are consistent.
    """
    # Odoo sometimes returns a window action's `context` as an UNEVALUATED
    # string expression (e.g. account.move.action_reverse) rather than a dict.
    # We cannot evaluate that safely (it references the server-side env), so we
    # fall back to building the active_model/active_ids pairing from the origin
    # record, which is what the wizard's default_get needs anyway.
    raw = action.get("context")
    ctx = dict(raw) if isinstance(raw, dict) else {}
    ctx.setdefault("active_model", origin_model)
    ctx.setdefault("active_ids", list(origin_ids or []))
    if origin_ids:
        ctx.setdefault("active_id", origin_ids[0])
    return ctx


def _apply_backorder(
    connection: OdooConnectionProtocol,
    action: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    ctx = _build_context(action, origin_model, origin_ids)
    # button_validate puts default_pick_ids in the action context; derive it from
    # the originating pickings if it did not survive the RPC round-trip.
    if "default_pick_ids" not in ctx and origin_ids:
        ctx["default_pick_ids"] = [(4, pid) for pid in origin_ids]
    # process()/process_cancel_backorder() act on context['button_validate_picking_ids'];
    # without it the wizard returns True and validates NOTHING. Odoo sets this key
    # when it opens the wizard; ensure it from the originating pickings as a guard
    # so we cannot silently no-op.
    if "button_validate_picking_ids" not in ctx and origin_ids:
        ctx["button_validate_picking_ids"] = list(origin_ids)
    wiz_id = connection.create("stock.backorder.confirmation", {}, context=ctx)
    method = "process" if data.get("create_backorder") else "process_cancel_backorder"
    # process()/process_cancel_backorder() read button_validate_picking_ids from
    # the CALL context (env.context), not from the wizard record, then re-run
    # button_validate(skip_backorder=True) on those pickings. Passing ctx only to
    # create() leaves the completion call's context empty, so process() hits its
    # `return True` no-op and validates nothing (a silent false success). The
    # context must travel with the completion call too. Verified against Odoo 19
    # (stock/wizard/stock_backorder_confirmation.py: process).
    result = connection.call_method(
        "stock.backorder.confirmation", method, ids=[wiz_id], context=ctx
    )
    result, texts = _answer_sms(connection, result, data.get("send_sms"), ctx)
    verb = "with a backorder" if data.get("create_backorder") else "without a backorder"
    pickings = list(ctx.get("button_validate_picking_ids") or [])
    message = confirm_state(connection, "stock.picking", pickings, "done", f"Validated {verb}.")
    if data.get("create_backorder"):
        message += backorders_of(connection, pickings)
    return {"completion_method": method, "result": result, "message": message + texts}


def _answer_sms(
    connection: OdooConnectionProtocol, result: Any, send_sms: Optional[bool], ctx: Dict[str, Any]
) -> Tuple[Any, str]:
    """Go on past the SMS question Odoo asks before it validates, and say so when
    the answer changed the company's setting.

    ``stock_sms`` installs itself, so the first delivery of a new company gets
    it after the backorder wizard. Until it is answered nothing is validated.
    """
    if not isinstance(result, dict) or result.get("res_model") != "confirm.stock.sms":
        return result, ""
    if send_sms is None:
        raise ValidationError(
            "Nothing was validated yet: Odoo also asks whether to text customers on delivery. "
            "Call again with send_sms added to the decision: false switches those texts off "
            "for the company, true sends them (paid SMS credits)."
        )
    own = result.get("context")
    method = "send_sms" if send_sms else "dont_send_sms"
    done = connection.call_method(
        "confirm.stock.sms",
        method,
        ids=[result["res_id"]],
        context=own if isinstance(own, dict) else ctx,
    )
    return done, "" if send_sms else " Texts on delivery are now off for the company."


def _apply_sms(
    connection: OdooConnectionProtocol,
    action: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    ctx = _build_context(action, origin_model, origin_ids)
    ctx.setdefault("button_validate_picking_ids", list(origin_ids))
    send = data["send_sms"]
    result, texts = _answer_sms(connection, {**action, "context": ctx}, send, ctx)
    message = confirm_state(connection, "stock.picking", list(origin_ids), "done", "Validated.")
    method = "send_sms" if send else "dont_send_sms"
    return {"completion_method": method, "result": result, "message": message + texts}


def _apply_register_payment(
    connection: OdooConnectionProtocol,
    action: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    ctx = _build_context(action, origin_model, origin_ids)
    return apply_register_payment(connection, ctx, data, origin_model, origin_ids)


def _apply_sale_cancel(
    connection: OdooConnectionProtocol,
    action: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    # On Odoo 17/18 sale.order.action_cancel returns this confirmation wizard
    # (state stays 'sale' until it is completed). Its order_id comes from the
    # action context (default_order_id); create with that context, then confirm.
    ctx = _build_context(action, origin_model, origin_ids)
    wiz_id = connection.create("sale.order.cancel", {}, context=ctx)
    result = connection.call_method("sale.order.cancel", "action_cancel", ids=[wiz_id], context=ctx)
    orders = list(origin_ids or []) if origin_model == "sale.order" else []
    message = confirm_state(connection, "sale.order", orders, "cancel", "Order cancelled.")
    return {"completion_method": "action_cancel", "result": result, "message": message}


def _apply_reverse_moves(
    connection: OdooConnectionProtocol,
    action: Dict[str, Any],
    data: Dict[str, Any],
    origin_model: str,
    origin_ids: List[int],
) -> Dict[str, Any]:
    # account.move.action_reverse opens this wizard; reverse_moves() books the
    # credit note (the audit-safe undo of a posted/paid invoice, since Odoo
    # forbids deleting posted accounting entries).
    ctx = _build_context(action, origin_model, origin_ids)
    vals = {k: v for k, v in data.items() if v is not None}
    _refuse_second_credit_note(
        connection, origin_model, origin_ids, vals.pop("credit_notes_before", None)
    )
    # action_reverse returns its context as an unevaluated string, so the
    # wizard's defaults (move_ids, the required journal_id) do not populate from
    # it over RPC. Make the wizard self-contained: target the origin move(s) and
    # default the credit-note journal to the invoice's own journal.
    vals.setdefault("move_ids", [(6, 0, list(origin_ids or []))])
    if "journal_id" not in vals and origin_ids:
        mv = connection.search_read("account.move", [["id", "=", origin_ids[0]]], ["journal_id"])
        if mv and mv[0].get("journal_id"):
            vals["journal_id"] = mv[0]["journal_id"][0]
    moves = list(origin_ids or []) if origin_model == "account.move" else []
    before = credit_note_ids(connection, moves)
    wiz_id = connection.create("account.move.reversal", vals, context=ctx)
    result = connection.call_method(
        "account.move.reversal", "reverse_moves", ids=[wiz_id], context=ctx
    )
    return {
        "completion_method": "reverse_moves",
        "result": result,
        "message": confirm_credit_note(connection, moves, before),
    }


def _refuse_second_credit_note(
    connection: OdooConnectionProtocol, model: str, ids: List[int], expected: Optional[int]
) -> None:
    """The same call twice made two full credit notes. A second one can be
    meant (two partial credits), so it names how many there are already."""
    known = credit_note_ids(connection, ids) if model == "account.move" else None
    if not known:
        return
    rows = read_rows(connection, "account.move", known, ["display_name", "state", "amount_total"])
    live = [r for r in rows if r.get("state") != "cancel"]
    if not live or expected == len(live):
        return
    names = ", ".join(
        f"{r.get('display_name')} (id {r.get('id')}, {r.get('state')}, {r.get('amount_total')})"
        for r in live
    )
    raise ValidationError(
        f"This invoice has a credit note already: {names}. Nothing was created. "
        f"To create another one, confirm with the user and add credit_notes_before: {len(live)}."
    )


class WizardHandler:
    """Knows how to ask the follow-up and how to complete one wizard."""

    def __init__(
        self,
        res_model: str,
        schema: type[BaseModel],
        apply: Callable[..., Dict[str, Any]],
        prompt: str,
    ):
        self.res_model = res_model
        self.schema = schema
        self.apply = apply
        self.prompt = prompt


WIZARD_REGISTRY: Dict[str, WizardHandler] = {
    "stock.backorder.confirmation": WizardHandler(
        "stock.backorder.confirmation",
        BackorderDecision,
        _apply_backorder,
        "This delivery is not fully done. Create a backorder for the remaining quantity?",
    ),
    "confirm.stock.sms": WizardHandler(
        "confirm.stock.sms",
        SmsDecision,
        _apply_sms,
        "Text customers when their order is delivered (paid SMS credits)? "
        "No switches these texts off for the whole company.",
    ),
    "account.payment.register": WizardHandler(
        "account.payment.register",
        RegisterPaymentDecision,
        _apply_register_payment,
        "Register a payment for this record? Set journal, amount and date, or accept the defaults.",
    ),
    "sale.order.cancel": WizardHandler(
        "sale.order.cancel",
        CancelOrderDecision,
        _apply_sale_cancel,
        "Cancel this sales order? Re-call with decision={} to confirm.",
    ),
    "account.move.reversal": WizardHandler(
        "account.move.reversal",
        ReverseMovesDecision,
        _apply_reverse_moves,
        "Create a credit note reversing this invoice? Set a reason/date or accept the defaults.",
    ),
}


def get_handler(action: Optional[Dict[str, Any]]) -> Optional[WizardHandler]:
    """Return the handler for a returned action dict, or None if unknown."""
    if not isinstance(action, dict):
        return None
    return WIZARD_REGISTRY.get(action.get("res_model"))


def followup_descriptor(handler: WizardHandler) -> Dict[str, Any]:
    """Describe a wizard's decision fields for the deferred (mode 3) response."""
    schema = handler.schema.model_json_schema()
    return {
        "wizard": handler.res_model,
        "decision_fields": schema.get("properties", {}),
        "hint": (
            "Call this tool again with decision={...} to complete this wizard, "
            "or use a client that supports MCP elicitation."
        ),
    }
