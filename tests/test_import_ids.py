"""record_import: shared external ids are refused, created and updated are told apart."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler


async def run(fields, data, known=(), unreadable=False):
    connection = Mock(is_authenticated=True)
    connection.load_records.side_effect = lambda m, f, d, c: {"ids": list(range(1, len(d) + 1))}
    connection.search_read.return_value = [
        {"module": x.split(".")[0], "name": x.split(".")[1]} for x in known
    ]
    if unreadable:
        connection.search_read.side_effect = Exception("no access")
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, connection, Mock(), Mock(url="http://odoo"))
    return connection, await handler._handle_import_records_tool("res.partner", fields, data)


@pytest.mark.asyncio
async def test_two_rows_with_one_external_id_import_nothing():
    rows = [["k1", "A"], ["k2", "B"], ["k1 ", "C"]]
    with pytest.raises(ValidationError, match="'k1' in rows 0, 2.*Nothing was imported"):
        await run(["id", "name"], rows)


@pytest.mark.asyncio
async def test_empty_ids_may_repeat():
    _, result = await run(["id", "name"], [["", "A"], ["", "B"]])
    assert "created 2" in result["message"]


@pytest.mark.asyncio
async def test_created_and_updated_are_counted():
    rows = [["k1", "A"], ["mod.k2", "B"], ["k3", "C"]]
    _, result = await run(["id", "name"], rows, known=["__import__.k1", "mod.k2", "other.k3"])
    assert "1 created, 2 updated" in result["message"]


@pytest.mark.asyncio
async def test_unknown_when_the_ids_cannot_be_read():
    _, result = await run(["id", "name"], [["k1", "A"]], unreadable=True)
    assert "created or updated" in result["message"]


@pytest.mark.asyncio
async def test_a_stock_count_goes_on_the_line_the_product_has():
    """Without Odoo's inventory mode, counting 70 where 48 was known gave 118."""
    fields = ["product_id/.id", "location_id/.id", "inventory_quantity"]
    connection, _ = await run([*fields], [["1", "5", "70"]])
    assert connection.load_records.call_args.args[1:3] == (fields, [["1", "5", "70"]])
    connection.load_records.side_effect = lambda m, f, d, c: {"ids": [1]}
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, connection, Mock(), Mock(url="http://odoo"))
    connection.fields_get.return_value = {}
    connection.create.return_value = 1
    connection.create_bulk.return_value = [1]
    connection.read.return_value = [{"id": 1}]
    await handler._handle_import_records_tool("stock.quant", fields, [["1", "5", "70"]])
    assert connection.load_records.call_args.args[3] == {"inventory_mode": True}
    values = {"product_id": 1, "location_id": 5, "inventory_quantity": 70}
    await handler._handle_create_record_tool("stock.quant", values)
    assert connection.create.call_args.kwargs["context"] == {"inventory_mode": True}
    await handler._handle_create_records_tool("stock.quant", [values])
    assert connection.create_bulk.call_args.kwargs["context"] == {"inventory_mode": True}
