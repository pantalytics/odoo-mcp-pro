"""Up to Odoo 16 cancelling a booked payment or invoice leaves its bookings.

Walked on Odoo 16: `account.payment.action_cancel` on a posted payment answered
"posted -> cancel" and the invoice stayed paid, with 0.00 open. The form only
offers Cancel in draft. From 17 on Odoo resets to draft itself.
"""

import pytest

from mcp_server_odoo.error_handling import ValidationError
from tests.test_method_outcome import Odoo, run


def _odoo(major, model="account.payment", state="posted"):
    rows = {model: [{"id": 9, "display_name": "PBNK1/2026/00009", "state": state}]}
    odoo = Odoo(rows, lambda r: r[model][0].update(state="cancel"))
    odoo.get_server_version = lambda: {"server_version_info": [major, 0, 0, "final", 0, ""]}
    return odoo


@pytest.mark.asyncio
@pytest.mark.parametrize("major", [14, 15, 16])
@pytest.mark.parametrize(
    "model, cancel, draft",
    [
        ("account.payment", "action_cancel", "action_draft"),
        ("account.move", "button_cancel", "button_draft"),
    ],
)
async def test_a_booked_one_goes_to_draft_first(major, model, cancel, draft):
    odoo = _odoo(major, model)
    with pytest.raises(ValidationError, match=f"PBNK1/2026/00009.*{draft}") as refused:
        await run(odoo, model, cancel, [9])
    assert "Nothing was cancelled" in str(refused.value)
    assert odoo.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("major, state", [(16, "draft"), (17, "posted"), (19, "posted")])
async def test_cancel_goes_on_where_odoo_does_it_right(major, state):
    result = await run(_odoo(major, state=state), "account.payment", "action_cancel", [9])
    assert f"{state} -> cancel" in result["message"]


@pytest.mark.asyncio
async def test_an_unknown_version_does_not_stop_the_cancel():
    odoo = _odoo(16)
    odoo.get_server_version = lambda: None
    result = await run(odoo, "account.payment", "action_cancel", [9])
    assert "posted -> cancel" in result["message"]
