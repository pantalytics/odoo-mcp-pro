"""method_execute says what Odoo's records show, not that a method "completed".

Walked on Odoo 19: applying a stock count twice emptied the stock, a vendor
bill posted twice and without VAT, all answered with "completed".
"""

import asyncio
import time
from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler


class Odoo:
    """Rows per model, fields per model; `on_call` is what a method really does."""

    def __init__(self, rows, on_call=None, fields=None, result=True):
        self.rows, self.on_call, self.result = rows, on_call, result
        self.fields = fields or {}
        self.is_authenticated, self._base_url = True, "http://odoo"
        self.calls = []

    def fields_get(self, model, attributes=None):
        names = self.fields.get(model) or {k for r in self.rows.get(model, []) for k in r}
        return {name: {"type": "char"} for name in names}

    def read(self, model, ids, fields=None):
        return [
            {k: v for k, v in row.items() if not fields or k in fields or k == "id"}
            for row in self.rows.get(model, [])
            if row["id"] in ids
        ]

    def search_count(self, model, domain):
        return len(self.rows.get(model, []))

    def call_method(self, model, method, /, ids=None, **kwargs):
        self.calls.append((model, method, ids))
        if self.on_call:
            self.on_call(self.rows)
        return self.result


async def run(odoo, model, method, ids, **kwargs):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, odoo, Mock(), Mock(url="http://odoo"))
    return await handler._handle_execute_method_tool(model, method, ids=ids, **kwargs)


def _order(state):
    return {"sale.order": [{"id": 1, "display_name": "S00001", "state": state}]}


@pytest.mark.asyncio
async def test_a_state_that_moved_is_named():
    odoo = Odoo(_order("draft"), lambda rows: rows["sale.order"][0].update(state="sale"))
    message = (await run(odoo, "sale.order", "action_confirm", [1]))["message"]
    assert "S00001: state draft -> sale" in message


@pytest.mark.asyncio
async def test_a_state_that_did_not_move_is_not_called_completed():
    message = (await run(Odoo(_order("sale")), "sale.order", "action_x", [1]))["message"]
    assert "completed" not in message
    assert "nothing changed in" in message and "S00001: state sale" in message


@pytest.mark.asyncio
async def test_reading_costs_no_extra_reads():
    odoo = Odoo(_order("sale"))
    odoo.fields_get = Mock(side_effect=AssertionError("not for a read"))
    await run(odoo, "sale.order", "read", [1])


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["message_post", "write", "unlink", "copy"])
async def test_nothing_changed_is_not_said_of_work_a_state_does_not_show(method):
    message = (await run(Odoo(_order("sale")), "sale.order", method, [1]))["message"]
    assert message == f"sale.order.{method} ran without an error."


@pytest.mark.asyncio
async def test_a_model_without_a_state_only_says_it_ran():
    odoo = Odoo({"x.model": [{"id": 1, "display_name": "X"}]})
    message = (await run(odoo, "x.model", "do_it", [1]))["message"]
    assert "ran without an error" in message and "completed" not in message


# --- stock count -------------------------------------------------------------


def _quant(is_set):
    return {
        "stock.quant": [
            {
                "id": 8,
                "display_name": "WH/Stock",
                "quantity": 50.0,
                "inventory_quantity_set": is_set,
            }
        ]
    }


@pytest.mark.asyncio
async def test_a_count_already_applied_is_not_applied_again():
    odoo = Odoo(_quant(False))
    with pytest.raises(ValidationError, match="Nothing was applied") as error:
        await run(odoo, "stock.quant", "action_apply_inventory", [8])
    assert "50" in str(error.value)
    assert odoo.calls == []


@pytest.mark.asyncio
async def test_a_count_of_zero_that_is_set_is_applied():
    odoo = Odoo(_quant(True), lambda rows: rows["stock.quant"][0].update(quantity=0.0))
    result = await run(odoo, "stock.quant", "action_apply_inventory", [8])
    assert "WH/Stock: quantity 50.0 -> 0.0" in result["message"]
    assert len(odoo.calls) == 1


@pytest.mark.asyncio
async def test_an_odoo_without_the_set_field_is_left_alone():
    odoo = Odoo({"stock.quant": [{"id": 8, "display_name": "Q"}]})
    await run(odoo, "stock.quant", "action_apply_inventory", [8])
    assert len(odoo.calls) == 1


@pytest.mark.asyncio
async def test_a_count_applied_twice_at_once_is_applied_once():
    def apply(rows):
        time.sleep(0.02)
        rows["stock.quant"][0].update(quantity=70.0, inventory_quantity_set=False)

    odoo = Odoo(_quant(True), apply)
    call = ("stock.quant", "action_apply_inventory", [8])
    answers = await asyncio.gather(run(odoo, *call), run(odoo, *call), return_exceptions=True)
    assert [isinstance(a, ValidationError) for a in answers] == [False, True]
    assert len(odoo.calls) == 1


# --- posting -----------------------------------------------------------------


def _bill(**extra):
    row = {
        "id": 3,
        "display_name": "Draft bill",
        "name": False,
        "state": "draft",
        "move_type": "in_invoice",
        "amount_total": 415.0,
        "amount_tax": 0.0,
        "amount_total_signed": -415.0,
        "currency_id": [1, "EUR"],
        "company_currency_id": [1, "EUR"],
        "duplicated_ref_ids": [],
        "invoice_line_ids": [11],
        **extra,
    }
    line = {"id": 11, "display_type": "product", "tax_ids": [], "price_subtotal": 415.0}
    return {"account.move": [row], "account.move.line": [line]}


def _post(rows):
    rows["account.move"][0].update(state="posted", name="BILL/1", display_name="BILL/1")


@pytest.mark.asyncio
async def test_posting_names_number_total_tax_and_lines_without_tax():
    message = (await run(Odoo(_bill(), _post), "account.move", "action_post", [3]))["message"]
    assert "BILL/1: total 415.00 EUR, tax 0.00 EUR" in message
    assert "1 line without a tax" in message


@pytest.mark.asyncio
async def test_a_bill_entered_before_is_not_posted():
    rows = _bill(duplicated_ref_ids=[2])
    rows["account.move"].append({"id": 2, "display_name": "BILL/0 (R1)", "state": "posted"})
    odoo = Odoo(rows, _post)
    with pytest.raises(ValidationError, match=r"BILL/0 \(R1\).*Nothing was posted") as error:
        await run(odoo, "account.move", "action_post", [3])
    assert "post_duplicate" in str(error.value) and odoo.calls == []

    await run(odoo, "account.move", "action_post", [3], decision={"post_duplicate": True})
    assert len(odoo.calls) == 1


@pytest.mark.asyncio
async def test_a_draft_double_does_not_stop_the_posting_but_is_named():
    rows = _bill(duplicated_ref_ids=[2])
    rows["account.move"].append({"id": 2, "display_name": "Draft (R1)", "state": "draft"})
    message = (await run(Odoo(rows, _post), "account.move", "action_post", [3]))["message"]
    assert "Draft (R1)" in message


@pytest.mark.asyncio
async def test_two_equal_customer_invoices_on_a_day_are_named_not_refused():
    rows = _bill(move_type="out_invoice", duplicated_ref_ids=[2])
    rows["account.move"].append({"id": 2, "display_name": "INV/1", "state": "posted"})
    message = (await run(Odoo(rows, _post), "account.move", "action_post", [3]))["message"]
    assert "INV/1" in message


@pytest.mark.asyncio
async def test_foreign_currency_names_the_booked_amount_and_a_missing_rate():
    rows = _bill(currency_id=[2, "USD"])
    message = (await run(Odoo(rows, _post), "account.move", "action_post", [3]))["message"]
    assert "booked as 415.00 EUR" in message and "USD has no exchange rate" in message


@pytest.mark.asyncio
async def test_a_move_left_in_draft_is_not_a_success():
    result = await run(Odoo(_bill()), "account.move", "action_post", [3])
    assert result["success"] is False
    assert "Not posted" in result["message"]


@pytest.mark.asyncio
async def test_only_the_invoices_that_are_named_are_looked_into():
    rows = _bill()
    first = rows["account.move"][0]
    rows["account.move"] = [{**first, "id": i} for i in range(1, 41)]
    odoo = Odoo(rows, lambda r: [m.update(state="posted") for m in r["account.move"]])
    odoo.read = Mock(side_effect=odoo.read)
    message = (await run(odoo, "account.move", "action_post", list(range(1, 41))))["message"]
    assert "and 30 more" in message
    assert odoo.read.call_count < 20
