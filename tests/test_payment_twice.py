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
