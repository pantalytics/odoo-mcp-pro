"""A completed wizard is confirmed by reading the records back, not by its return value (#183)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools.wizards import WIZARD_REGISTRY


class FakeOdoo:
    """Answers search_read from `rows[model]`; `on_complete` is what the wizard really does."""

    def __init__(self, rows, result=True, on_complete=None, unreadable=False):
        self.rows, self.result = rows, result
        self.on_complete, self.unreadable = on_complete, unreadable
        self.create = MagicMock(return_value=99)

    def read(self, model, ids, fields):
        return []

    def search_read(self, model, domain, fields, **kwargs):
        if self.unreadable:
            raise RuntimeError("no read access")
        field, _, wanted = domain[0]
        wanted = wanted if isinstance(wanted, list) else [wanted]
        return [row for row in self.rows.get(model, []) if row.get(field) in wanted]

    def call_method(self, model, method, ids=None, context=None):
        if self.on_complete:
            self.on_complete(self.rows)
        return self.result


def run(connection, wizard, model, ids, data=None, context=None):
    action = {"res_model": wizard, "context": context or {}}
    return WIZARD_REGISTRY[wizard].apply(connection, action, data or {}, model, ids)["message"]


def validate(rows):
    rows["stock.picking"][0]["state"] = "done"
    rows["stock.picking"].append(
        {"id": 6, "name": "WH/OUT/6", "state": "assigned", "backorder_id": 5}
    )


def picking():
    return {"stock.picking": [{"id": 5, "name": "WH/OUT/5", "state": "assigned"}]}


BACKORDER = ("stock.backorder.confirmation", "stock.picking", [5], {"create_backorder": True})


def test_backorder_names_the_picking_and_its_backorder():
    message = run(FakeOdoo(picking(), on_complete=validate), *BACKORDER)
    assert "WH/OUT/5 (id 5)" in message and "Backorder: WH/OUT/6 (id 6)" in message


def test_backorder_that_validated_nothing_is_an_error():
    with pytest.raises(ValidationError, match="WH/OUT/5 .* is 'assigned'"):
        run(FakeOdoo(picking()), *BACKORDER)


def test_backorder_that_validated_only_some_pickings_says_which():
    rows = picking()
    rows["stock.picking"].append({"id": 7, "name": "WH/OUT/7", "state": "assigned"})
    with pytest.raises(ValidationError, match="only in part") as error:
        run(FakeOdoo(rows, on_complete=validate), BACKORDER[0], BACKORDER[1], [5, 7], BACKORDER[3])
    assert "WH/OUT/5 (id 5)" in str(error.value) and "WH/OUT/7 (id 7) is" in str(error.value)


@pytest.mark.parametrize("state, ok", [("cancel", True), ("sale", False)])
def test_sale_cancel_checks_the_order(state, ok):
    odoo = FakeOdoo({"sale.order": [{"id": 3, "name": "S3", "state": state}]})
    if ok:
        assert "S3 (id 3)" in run(odoo, "sale.order.cancel", "sale.order", [3])
        return
    with pytest.raises(ValidationError, match="S3 .* is 'sale'"):
        run(odoo, "sale.order.cancel", "sale.order", [3])


def test_payment_is_named_from_the_returned_action():
    rows = {"account.payment": [{"id": 8, "name": "PBNK1/8", "state": "paid"}]}
    one = {"res_model": "account.payment", "res_id": 8}
    many = {"res_model": "account.payment", "domain": [("id", "in", [8])]}
    for result in (one, many):
        message = run(FakeOdoo(rows, result), "account.payment.register", "account.move", [1])
        assert "PBNK1/8 (id 8), state 'paid'" in message


def test_payment_without_a_payment_record_is_an_error():
    result = {"res_model": "account.payment", "domain": [("id", "in", [])]}
    with pytest.raises(ValidationError, match="created no payment"):
        run(FakeOdoo({}, result), "account.payment.register", "account.move", [1])


def test_payment_that_odoo_does_not_name_is_not_claimed():
    message = run(FakeOdoo({}, True), "account.payment.register", "account.move", [1])
    assert "did not say which payment" in message


def test_credit_note_names_only_the_new_one():
    old = {"id": 20, "name": "RINV/20", "state": "posted", "reversed_entry_id": 1}
    new = {"id": 21, "name": "/", "state": "draft", "reversed_entry_id": 1}
    odoo = FakeOdoo(
        {"account.move": [old]}, on_complete=lambda rows: rows["account.move"].append(new)
    )
    message = run(odoo, "account.move.reversal", "account.move", [1], {"journal_id": 2})
    assert "id 21, state 'draft'" in message and "RINV/20" not in message


def test_credit_note_that_was_not_created_is_an_error():
    with pytest.raises(ValidationError, match="no new credit note"):
        run(FakeOdoo({}), "account.move.reversal", "account.move", [1], {"journal_id": 2})


@pytest.mark.parametrize(
    "wizard, model",
    [
        ("stock.backorder.confirmation", "stock.picking"),
        ("sale.order.cancel", "sale.order"),
        ("account.move.reversal", "account.move"),
    ],
)
def test_a_failed_read_back_is_not_a_failed_call(wizard, model):
    message = run(FakeOdoo({}, unreadable=True), wizard, model, [1], {"journal_id": 2})
    assert "could not be read back" in message
