"""An attachment created with `datas` on an Odoo that only has `raw` (#238)."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.attachment_content import map_attachment_content

NEW_ODOO = {  # saas-19.3, 20: no datas
    "id": {"type": "integer"},
    "name": {"type": "char"},
    "display_name": {"type": "char"},
    "raw": {"type": "binary"},
    "mimetype": {"type": "char"},
    "res_model": {"type": "char"},
    "res_id": {"type": "many2one_reference"},
}
OLD_ODOO = {**NEW_ODOO, "datas": {"type": "binary"}}


def _conn(fields):
    conn = Mock()
    conn.is_authenticated = True
    conn._base_url = "http://odoo"
    conn.fields_get.return_value = fields
    conn.create.return_value = 9
    conn.create_bulk.return_value = [9, 10]
    conn.read.return_value = [{"id": 9, "name": "a.txt", "display_name": "a.txt"}]
    conn.write.return_value = True
    return conn


def _handler(conn):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
    return OdooToolHandler(app, conn, Mock(), Mock(url="http://odoo"))


VALS = {"name": "a.txt", "datas": "aGVsbG8=", "res_model": "res.partner", "res_id": 3}


@pytest.mark.asyncio
async def test_record_create_writes_datas_as_raw_where_there_is_no_datas():
    conn = _conn(NEW_ODOO)
    result = await _handler(conn)._handle_create_record_tool("ir.attachment", dict(VALS))
    assert result["success"] is True
    sent = conn.create.call_args.args[1]
    assert sent["raw"] == "aGVsbG8=" and "datas" not in sent


@pytest.mark.asyncio
async def test_an_odoo_with_datas_gets_datas():
    conn = _conn(OLD_ODOO)
    await _handler(conn)._handle_create_record_tool("ir.attachment", dict(VALS))
    assert conn.create.call_args.args[1] == VALS


@pytest.mark.asyncio
async def test_records_create_and_update_map_too():
    conn = _conn(NEW_ODOO)
    handler = _handler(conn)
    await handler._handle_create_records_tool("ir.attachment", [dict(VALS), dict(VALS)])
    assert all("raw" in v and "datas" not in v for v in conn.create_bulk.call_args.args[1])

    await handler._handle_update_record_tool("ir.attachment", 9, {"datas": "eA=="})
    assert conn.write.call_args.args[2] == {"raw": "eA=="}

    await handler._handle_update_records_tool("ir.attachment", [9], {"datas": "eA=="})
    assert conn.write.call_args.args[2] == {"raw": "eA=="}


@pytest.mark.asyncio
async def test_other_models_and_both_fields_are_left_alone():
    conn = _conn(NEW_ODOO)
    other = [{"datas": "x"}]
    assert await map_attachment_content(conn, "res.partner", other) is other
    both = [{"datas": "x", "raw": "y"}]
    assert await map_attachment_content(conn, "ir.attachment", both) is both
    conn.fields_get.assert_not_called()


@pytest.mark.asyncio
async def test_the_callers_dict_is_not_changed():
    conn = _conn(NEW_ODOO)
    vals = dict(VALS)
    (mapped,) = await map_attachment_content(conn, "ir.attachment", [vals])
    assert "datas" in vals and "raw" in mapped
