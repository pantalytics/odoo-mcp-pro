"""The payment form offers the overpay choice its own error card talks about.

The server refuses an amount above what is open with "add overpay: true",
which is right for the assistant and meaningless to a person in the form:
there was no such field. The form now has a tick box that sends
``overpay: true``, keeps itself open on a refusal, and says the refusal in
the form's words. The regex the form uses must match the server's sentence,
or the card falls back to the field name again.
"""

import re
from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.apps import register_payment_html

HTML = register_payment_html()


def _form_regex():
    found = re.search(r"var OVERPAY_HINT = /(.+)/;", HTML)
    assert found, "the form has no OVERPAY_HINT pattern"
    return re.compile(found.group(1))


async def _server_refusal():
    conn = Mock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8069"
    conn.create.return_value = 77
    conn.call_method.side_effect = [
        {"type": "ir.actions.act_window", "res_model": "account.payment.register"}
    ]
    conn.read.side_effect = [
        [{"id": 77, "payment_difference": -900.0, "currency_id": [1, "EUR"]}],
        [{"id": 5, "display_name": "INV/1"}],
    ]
    app = Mock()
    app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
    handler = OdooToolHandler(app, conn, Mock(), Mock(url="http://localhost:8069"))
    with pytest.raises(ValidationError) as exc:
        await handler._handle_execute_method_tool(
            "account.move", "action_register_payment", ids=[5], decision={"amount": 1000.0}
        )
    return str(exc.value)


def test_the_form_has_an_overpay_tick_box_that_sends_overpay():
    assert re.search(r'name: "overpay", type: "checkbox"', HTML)
    assert 'if (fd.get("overpay")) decision.overpay = true;' in HTML
    assert "Keep the extra as credit" in HTML


@pytest.mark.asyncio
async def test_the_servers_refusal_is_said_in_the_forms_words():
    text = await _server_refusal()
    hint = _form_regex()

    assert hint.search(text), text
    in_form = hint.sub(" To pay it anyway, tick Keep the extra as credit and register again.", text)
    assert "overpay" not in in_form
    assert in_form.endswith(
        "Nothing was paid. To pay it anyway, tick Keep the extra as credit and register again."
    )
    assert "To pay it anyway, tick Keep the extra as credit and register again." in HTML
    assert "To pay it anyway, ask the assistant to keep the extra as credit." in HTML


def test_a_payment_already_registered_can_be_repeated_from_the_form():
    """The form's pattern reads the amount out of the server's own sentence."""
    from tests.test_payment_twice import Odoo, pay

    odoo = Odoo()
    pay(odoo, amount=100)
    with pytest.raises(ValidationError) as exc:
        pay(odoo, amount=100)
    found = re.search(r"var AGAIN_HINT = /(.+)/;", HTML)
    assert found
    asked = re.search(found.group(1).replace("[\\d.]", "[0-9.]"), str(exc.value))
    assert asked and float(asked.group(1)) == 100.0
    assert 'name: "again", type: "checkbox"' in HTML
    assert "decision.paid_before = paidBefore" in HTML
    assert "paid_before" not in str(exc.value).replace(asked.group(0), "")


def test_a_refusal_keeps_the_form_open():
    """The submit path no longer replaces the form with a bare error card."""
    submit_path = HTML[HTML.index("function onSubmit()") : HTML.index("submit.addEventListener")]
    assert "show(card(" not in submit_path
    assert "refused(" in submit_path


def test_no_em_dash_in_the_form():
    assert "—" not in HTML and "–" not in HTML
