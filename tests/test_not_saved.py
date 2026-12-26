"""An update that Odoo answered with success but did not keep is said so (#153)."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.not_saved import not_saved

FIELDS = {
    "name": {"type": "char", "string": "Name"},
    "property_product_pricelist": {"type": "many2one", "store": False, "relation": "x"},
    "password": {"type": "char", "store": False},
    "category_id": {"type": "many2many", "relation": "y"},
}


class Odoo:
    """Keeps every value except those in `ignores`."""

    is_authenticated, _base_url = True, "http://odoo"

    def __init__(self, *ignores):
        self.ignores = ignores
        self.row = {
            "id": 3,
            "name": "A",
            "property_product_pricelist": False,
            "password": "",
            "category_id": [1],
        }

    def fields_get(self, model, attributes=None):
        return FIELDS

    def read(self, model, ids, fields=None):
        return [dict(self.row)]

    def write(self, model, ids, values, context=None):
        for name, value in values.items():
            if name in self.ignores:
                continue
            if name == "property_product_pricelist":
                value = [value, "List"]
            if name == "category_id":
                value = self.row[name] + [c[1] for c in value]
            self.row[name] = value
        return True


async def update(odoo, values):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, odoo, Mock(), Mock(url="http://odoo"))
    return await handler._handle_update_record_tool("res.partner", 3, values)


@pytest.mark.asyncio
async def test_a_price_list_that_was_not_kept():
    result = await update(Odoo("property_product_pricelist"), {"property_product_pricelist": 7})
    assert result["success"] is False
    assert result["not_saved"] == ["property_product_pricelist"]
    assert "Nothing was saved" in result["message"] and "Successfully" not in result["message"]


@pytest.mark.asyncio
async def test_one_of_two_fields_was_not_kept():
    result = await update(
        Odoo("property_product_pricelist"), {"name": "B", "property_product_pricelist": 7}
    )
    assert result["success"] is True
    assert "Not saved: property_product_pricelist" in result["message"]
    assert "Changed: name" in result["message"]


@pytest.mark.asyncio
async def test_a_tag_that_does_not_show_may_be_archived():
    """Odoo leaves an archived tag out of the list, also right after linking it."""
    result = await update(Odoo("category_id"), {"category_id": [[4, 9, 0]]})
    assert result["success"] is True and "not_saved" not in result


@pytest.mark.asyncio
async def test_a_kept_price_list_and_a_password_are_not_doubted():
    result = await update(Odoo("password"), {"property_product_pricelist": 7, "password": "x"})
    assert "not_saved" not in result and result["success"] is True


@pytest.mark.parametrize(
    ("kind", "now", "asked", "lost"),
    [
        ("float", 1.23, 1.2312, False),
        ("float", 1.0, 2.0, True),
        ("date", "2026-01-05", "2026-01-05", False),
        ("date", False, "2026-01-05", True),
        ("datetime", "2026-01-05 10:00:00", "2026-01-05T10:00", False),
        ("boolean", False, None, False),
        ("many2one", [5, "X"], 5, False),
        ("many2one", [5, "X"], False, True),
        ("many2many", [1, 2], [[6, 0, [2, 1]]], False),
        ("many2many", [1, 2], [1], True),
        ("many2many", [1, 2], False, True),
        ("many2many", [1], [[6, 0, [1, 9]]], False),
        ("one2many", [1], [[0, 0, {}]], False),
        ("one2many", [1], [[2, 1, 0]], True),
        ("selection", "a", "b", True),
        ("char", "a", "a ", False),
    ],
)
def test_what_counts_as_kept(kind, now, asked, lost):
    rows = {1: {"id": 1, "f": now}}
    assert bool(not_saved({"f": asked}, rows, rows, {"f": kind}, [1])) is lost
