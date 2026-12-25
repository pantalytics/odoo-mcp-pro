"""Wizards that ask a second question, are asked for a second time, or come after the work."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler

BACKORDER = {
    "type": "ir.actions.act_window",
    "res_model": "stock.backorder.confirmation",
    "target": "new",
    "context": {"button_validate_picking_ids": [1]},
}
SMS = {
    "type": "ir.actions.act_window",
    "res_model": "confirm.stock.sms",
    "res_id": 6,
    "target": "new",
    "context": {"button_validate_picking_ids": [1], "skip_backorder": True},
}


class Warehouse:
    """Validating asks about a backorder (when `short`) and then about texts."""

    is_authenticated, _base_url = True, "http://odoo"

    def __init__(self, short=True, sms=True):
        self.short, self.sms, self.state, self.calls = short, sms, "assigned", []

    def fields_get(self, model, attributes=None):
        return {"state": {"type": "selection"}}

    def read(self, model, ids, fields=None):
        return [{"id": 1, "display_name": "OUT/1", "state": self.state}]

    def search_read(self, model, domain, fields):
        if domain[0][0] == "backorder_id":
            return [{"id": 2, "name": "OUT/2", "state": "assigned"}]
        return [{"id": 1, "name": "OUT/1", "state": self.state}]

    def create(self, model, vals, context=None):
        return 5

    def call_method(self, model, method, /, ids=None, context=None, **kwargs):
        self.calls.append((model, method, context))
        if model == "stock.picking" and self.short:
            return BACKORDER
        if model != "confirm.stock.sms" and self.sms:
            return SMS
        self.state = "done"
        return True


async def execute(odoo, model, method, ids, decision=None):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, odoo, Mock(), Mock(url="http://odoo"))
    return await handler._handle_execute_method_tool(model, method, ids=ids, decision=decision)


async def validate(odoo, decision=None):
    return await execute(odoo, "stock.picking", "button_validate", [1], decision)


@pytest.mark.asyncio
async def test_a_backorder_followed_by_the_sms_question_is_not_called_validated():
    odoo = Warehouse()
    with pytest.raises(ValidationError, match="Nothing was validated yet.*send_sms"):
        await validate(odoo, {"create_backorder": True})
    assert odoo.state == "assigned"


@pytest.mark.asyncio
@pytest.mark.parametrize(("send", "method"), [(False, "dont_send_sms"), (True, "send_sms")])
async def test_both_answers_in_one_call_validate_it(send, method):
    odoo = Warehouse()
    result = await validate(odoo, {"create_backorder": True, "send_sms": send})
    assert result["result_kind"] == "completed" and odoo.state == "done"
    assert "OUT/2" in result["message"]
    model, called, context = odoo.calls[-1]
    assert (model, called) == ("confirm.stock.sms", method)
    assert context["skip_backorder"] is True
    assert ("now off for the company" in result["message"]) is (not send)


@pytest.mark.asyncio
async def test_the_sms_question_alone():
    odoo = Warehouse(short=False)
    asked = await validate(odoo)
    assert "send_sms" in asked["followup"]["decision_fields"]
    assert "off for the whole company" in asked["message"]
    result = await validate(odoo, {"send_sms": False})
    assert result["result_kind"] == "completed" and odoo.state == "done"


class Books:
    """An invoice with one credit note, or a bill that Odoo posts and then asks."""

    is_authenticated, _base_url = True, "http://odoo"

    def __init__(self, wizard):
        self.wizard, self.state, self.notes = wizard, "draft", [8]

    def fields_get(self, model, attributes=None):
        return {n: {"type": "char"} for n in ("state", "amount_total", "move_type")}

    def read(self, model, ids, fields=None):
        return [
            {"id": i, "display_name": f"M{i}", "state": self.state, "amount_total": 10.0}
            for i in ids
        ]

    def search_read(self, model, domain, fields):
        return [{"id": i, "name": f"R{i}", "state": "draft"} for i in self.notes]

    def create(self, model, vals, context=None):
        return 5

    def call_method(self, model, method, /, ids=None, **kwargs):
        if method == "get_views":
            arch = '<form><button type="object" name="action_send" string="Send"/></form>'
            return {"views": {"form": {"arch": arch}}}
        if method == "action_post":
            self.state = "posted"
        if model == "account.move.reversal":
            self.notes.append(9)
            return True
        return {"type": "ir.actions.act_window", "res_model": self.wizard, "target": "new"}


@pytest.mark.asyncio
async def test_a_second_credit_note_names_the_first():
    odoo = Books("account.move.reversal")
    with pytest.raises(ValidationError, match="M8 .*Nothing was created.*credit_notes_before: 1"):
        await execute(odoo, "account.move", "action_reverse", [1], {})
    result = await execute(odoo, "account.move", "action_reverse", [1], {"credit_notes_before": 1})
    assert "R9" in result["message"] and odoo.notes == [8, 9]


@pytest.mark.asyncio
async def test_a_dialog_after_the_posting_is_not_nothing_was_changed():
    """Odoo asks about automatic posting after the third bill of a vendor."""
    odoo = Books("account.autopost.bills.wizard")
    result = await execute(odoo, "account.move", "action_post", [1])
    assert result["success"] is True and result["result_kind"] == "action"
    assert "nothing was changed" not in result["message"] and "Posted: M1" in result["message"]


@pytest.mark.asyncio
async def test_an_unknown_wizard_names_the_calls_that_finish_it():
    odoo = Books("account.move.send.wizard")
    message = (await execute(odoo, "account.move", "action_invoice_sent", [1]))["message"]
    assert "nothing was changed" in message and "action_send (Send)" in message
    assert '"active_ids": [1]' in message
