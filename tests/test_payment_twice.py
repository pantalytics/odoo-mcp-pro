"""An invoice is not paid twice by the same call (walked on Odoo 19).

From Odoo 18 a payment without an outstanding account books nothing: the open
amount stays, so a repeated call paid again.
"""

import json
from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools.wizard_payment import apply_register_payment, registered_payments


class Odoo:
    """One invoice of 300 EUR; `books` False is a payment waiting for the bank."""

    def __init__(self, books=False, waiting="in_process", payments=()):
        self.books, self.waiting = books, waiting
        self.payments = [dict(p) for p in payments]
        self.wizards = {}

    def fields_get(self, model, attributes=None):
        if model == "account.payment":
            names = ["draft", "in_process", "paid"]
            if self.waiting == "paid":
                names = ["draft", "paid", "reconciled"]
            fields = ("display_name", "amount", "currency_id", "date", "move_id", "invoice_ids")
            return {
                "state": {"type": "selection", "selection": [[n, n] for n in names]},
                **{f: {"type": "char"} for f in fields},
            }
        fields = ["invoice_payments_widget", "currency_id", "amount_residual", "name"]
        if not self.books:
            fields.append("matched_payment_ids")
        return {f: {"type": "char"} for f in fields}

    @property
    def residual(self):
        return 300.0 - (sum(p["amount"] for p in self.payments) if self.books else 0)

    def read(self, model, ids, fields=None):
        if model == "account.payment.register":
            amount = self.wizards[ids[0]].get("amount", self.residual)
            return [
                {
                    "id": ids[0],
                    "amount": amount,
                    "payment_difference": self.residual - amount,
                    "currency_id": [1, "EUR"],
                    "payment_date": "2026-01-05",
                }
            ]
        if model == "account.payment":
            return [p for p in self.payments if p["id"] in ids]
        content = [
            {"amount": p["amount"], "date": p["date"], "account_payment_id": p["id"], "ref": "P"}
            for p in self.payments
        ]
        return [
            {
                "id": 1,
                "display_name": "INV/1",
                "name": "INV/1",
                "currency_id": [1, "EUR"],
                "amount_residual": self.residual,
                "matched_payment_ids": [p["id"] for p in self.payments],
                "invoice_payments_widget": json.dumps({"content": content})
                if self.books
                else False,
            }
        ]

    def create(self, model, vals, context=None):
        self.wizards[len(self.wizards) + 1] = vals
        return len(self.wizards)

    def call_method(self, model, method, /, ids=None, **kwargs):
        amount = self.wizards[ids[0]].get("amount", self.residual)
        self.payments.append(
            {
                "id": len(self.payments) + 50,
                "display_name": f"PBNK/{len(self.payments) + 1}",
                "amount": amount,
                "currency_id": [1, "EUR"],
                "date": "2026-01-05",
                "state": "posted" if self.books else self.waiting,
                "move_id": [9, "x"] if self.books else False,
                "invoice_ids": [1],
            }
        )
        return {"res_model": "account.payment", "res_id": self.payments[-1]["id"]}

    def search_read(self, model, domain, fields):
        return [
            {"id": p["id"], "name": p["display_name"], "state": p["state"]}
            for p in self.payments[-1:]
        ]


def pay(odoo, **data):
    return apply_register_payment(odoo, {}, data, "account.move", [1])["message"]


@pytest.mark.parametrize("waiting", ["in_process", "paid"])
def test_the_same_payment_is_refused_while_the_first_is_in_process(waiting):
    odoo = Odoo(waiting=waiting)
    assert "Left to pay: INV/1: 0.00 EUR (300.00 EUR in process" in pay(odoo, amount=300)
    for data in ({"amount": 300}, {}, {"amount": 50}):
        with pytest.raises(ValidationError, match="PBNK/1: 300.00 EUR.*paid_before: 300.0"):
            pay(odoo, **data)
    assert len(odoo.payments) == 1


def test_a_second_payment_that_is_meant_goes_through_once():
    odoo = Odoo()
    pay(odoo, amount=100)
    assert "Left to pay: INV/1: 150.00 EUR" in pay(odoo, amount=50, paid_before=100)
    with pytest.raises(ValidationError, match="paid_before: 150.0"):
        pay(odoo, amount=50, paid_before=100)
    assert len(odoo.payments) == 2


def test_on_top_of_payments_in_process_the_open_amount_is_what_is_left():
    odoo = Odoo()
    pay(odoo, amount=100)
    with pytest.raises(ValidationError, match="200.00 EUR open.*300.00 EUR"):
        pay(odoo, paid_before=100)
    assert len(odoo.payments) == 1


def test_booked_payments_the_same_day_and_amount_ask_and_another_amount_does_not():
    odoo = Odoo(books=True)
    pay(odoo, amount=100)
    with pytest.raises(ValidationError, match="paid_before: 100.0"):
        pay(odoo, amount=100)
    assert "Left to pay: INV/1: 150.00 EUR" in pay(odoo, amount=50)


def test_paid_before_without_a_payment_is_not_accepted():
    with pytest.raises(ValidationError, match="no payment registered yet"):
        pay(Odoo(), amount=10, paid_before=10)


def test_an_odoo_that_says_nothing_has_no_earlier_payments():
    assert registered_payments(Mock(), "account.move", [1]) == []
    assert registered_payments(Mock(), "sale.order", [1]) == []


def test_a_payment_marked_as_paid_by_hand_is_asked_about():
    """Validate on the payment sets it to paid; the open amount is still as it was."""
    odoo = Odoo()
    pay(odoo)
    odoo.payments[0]["state"] = "paid"
    with pytest.raises(ValidationError, match="PBNK/1.*paid_before: 300.0"):
        pay(odoo)
    assert len(odoo.payments) == 1


class Plan(Odoo):
    """Three instalments of 100: the wizard offers one and compares with that."""

    def read(self, model, ids, fields=None):
        rows = super().read(model, ids, fields)
        if model == "account.payment.register":
            amount = self.wizards[ids[0]].get("amount", 100.0)
            rows[0].update(
                amount=amount,
                payment_difference=(100.0 if amount == 100 else 300.0) - amount,
                source_amount_currency=300.0,
                source_currency_id=[1, "EUR"],
            )
        return rows


def test_the_second_of_three_equal_instalments_is_not_more_than_is_open():
    odoo = Plan()
    pay(odoo, amount=100)
    pay(odoo, amount=100, paid_before=100)
    pay(odoo, amount=100, paid_before=200)
    with pytest.raises(ValidationError, match="0.00 EUR open"):
        pay(odoo, amount=100, paid_before=300)
    assert len(odoo.payments) == 3


def test_earlier_payments_that_cannot_be_read_are_said():
    odoo = Odoo()
    pay(odoo, amount=100)
    read = odoo.read

    def refuse(model, ids, fields=None):
        if model == "account.payment":
            raise RuntimeError("no access")
        return read(model, ids, fields)

    odoo.read = refuse
    assert "Earlier payments could not be checked" in pay(odoo, amount=100)


def test_one_payment_over_two_instalments_is_one_amount():
    odoo = Odoo(books=True)
    pay(odoo, amount=120)
    odoo.payments = [{**odoo.payments[0], "amount": part} for part in (90, 30)]
    with pytest.raises(ValidationError, match="paid_before: 120.0"):
        pay(odoo, amount=120)


def test_a_plan_paid_without_an_amount_does_not_pay_the_next_instalment_too():
    odoo = Plan(books=True)
    pay(odoo)
    with pytest.raises(ValidationError, match="paid_before: "):
        pay(odoo)
    assert len(odoo.payments) == 1
    pay(odoo, paid_before=odoo.payments[0]["amount"])


class LastInstalment(Odoo):
    """Two instalments, the first one booked: what the wizard offers is all that is open."""

    def read(self, model, ids, fields=None):
        rows = super().read(model, ids, fields)
        if model == "account.payment.register":
            rows[0].update(source_amount_currency=self.residual, source_currency_id=[1, "EUR"])
        return rows

    def search_count(self, model, domain):
        assert (model, domain[0]) == ("account.move.line", ["move_id", "in", [1]])
        return self.instalments


@pytest.mark.parametrize("instalments", [2, 1])
def test_the_last_instalment_is_not_paid_by_the_call_that_paid_the_one_before(instalments):
    """Walked on Odoo 18: 2 x 300, the same call twice paid both."""
    odoo = LastInstalment(books=True)
    odoo.instalments = instalments
    pay(odoo, amount=100)
    if instalments == 1:  # the rest after a part is not a repeat
        assert "Left to pay: INV/1: 0.00 EUR" in pay(odoo)
        return
    with pytest.raises(ValidationError, match="paid_before: 100.0"):
        pay(odoo)
    assert "Left to pay: INV/1: 0.00 EUR" in pay(odoo, paid_before=100)
    assert len(odoo.payments) == 2


class Twenty(Odoo):
    """Odoo 20 takes payments in process off the amount its wizard offers, and
    offers 0.00 while the instalment they are for is still open."""

    offered = 300.0

    def read(self, model, ids, fields=None):
        rows = super().read(model, ids, fields)
        if model == "account.payment.register":
            waiting = sum(p["amount"] for p in self.payments)
            amount = self.wizards[ids[0]].get("amount", max(0.0, self.offered - waiting))
            rows[0].update(
                amount=amount,
                payment_difference=self.offered - amount,
                source_amount_currency=300.0,
                source_currency_id=[1, "EUR"],
            )
        return rows


@pytest.mark.parametrize("offered, left", [(300.0, "0.00"), (100.0, "200.00")])
def test_no_payment_of_nothing_on_odoo_20(offered, left):
    odoo = Twenty(waiting="paid")
    odoo.offered = offered
    pay(odoo, amount=offered)
    with pytest.raises(ValidationError, match=f"{left} EUR open.*Nothing was paid"):
        pay(odoo, paid_before=offered)
    assert len(odoo.payments) == 1


def test_the_rest_without_an_amount_on_odoo_20():
    odoo = Twenty(waiting="paid")
    pay(odoo, amount=120)
    odoo.call_method = Mock(return_value=None)
    pay(odoo, paid_before=120)
    odoo.call_method.assert_called_once()
