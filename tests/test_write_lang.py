"""lang on the write tools goes to Odoo as context['lang'] (#259)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.odoo_connection import OdooConnection
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.write_values import lang_context
from tests.helpers.json2_fixtures import (  # noqa: F401
    _ok_response,
    connected_json2,
    json2_config,
)

FIELDS = {
    "id": {"type": "integer"},
    "name": {"type": "char", "translate": True},
    "company_id": {"type": "many2one", "relation": "res.company"},
}


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8069"
    conn.fields_get.return_value = FIELDS
    conn.read.return_value = [{"id": 7, "name": "X", "display_name": "X", "company_id": False}]
    conn.create.return_value = 7
    conn.create_bulk.return_value = [7, 8]
    conn.write.return_value = True
    return conn


@pytest.fixture
def handler(connection):
    app = MagicMock()
    app.tool = MagicMock(return_value=lambda f: f)
    return OdooToolHandler(app=app, connection=connection, access_controller=MagicMock())


@pytest.mark.asyncio
async def test_record_create_with_lang_and_company(handler, connection):
    await handler._handle_create_record_tool(
        "product.template", {"name": "Tisch", "company_id": 2}, lang="de_DE"
    )
    assert connection.create.call_args.kwargs["context"] == {
        "allowed_company_ids": [2],
        "lang": "de_DE",
    }


@pytest.mark.asyncio
async def test_record_update_with_lang(handler, connection):
    await handler._handle_update_record_tool("product.template", 7, {"name": "Tisch"}, lang="de_DE")
    assert connection.write.call_args.kwargs["context"] == {"lang": "de_DE"}


@pytest.mark.asyncio
async def test_records_create_with_lang(handler, connection):
    await handler._handle_create_records_tool("product.template", [{"name": "A"}], lang="fr_FR")
    assert connection.create_bulk.call_args.kwargs["context"] == {"lang": "fr_FR"}


@pytest.mark.asyncio
async def test_records_update_with_lang(handler, connection):
    await handler._handle_update_records_tool(
        "product.template", [7, 8], {"name": "A"}, lang="fr_FR"
    )
    assert connection.write.call_args.kwargs["context"] == {"lang": "fr_FR"}


@pytest.mark.asyncio
async def test_no_lang_leaves_the_context_alone(handler, connection):
    await handler._handle_update_record_tool("product.template", 7, {"name": "Table"})
    assert connection.write.call_args.kwargs["context"] is None


@pytest.mark.parametrize("bad", [3, ["de_DE"], True])
def test_lang_must_be_a_code(bad):
    with pytest.raises(ValidationError, match="lang"):
        lang_context(None, bad)


@pytest.mark.parametrize("empty", ["", "  "])
def test_empty_lang_is_no_lang(empty):
    assert lang_context({"allowed_company_ids": [2]}, empty) == {"allowed_company_ids": [2]}
    assert lang_context(None, empty) is None


def test_json2_sends_lang_in_the_context(connected_json2):  # noqa: F811
    conn, client = connected_json2
    client.post.return_value = _ok_response(True)

    conn.write("product.template", [7], {"name": "Tisch"}, context={"lang": "de_DE"})

    assert client.post.call_args[1]["json"]["context"] == {"lang": "de_DE"}


def test_xmlrpc_sends_lang_in_the_context():
    conn = OdooConnection.__new__(OdooConnection)
    conn.execute_kw = MagicMock(return_value=True)
    conn._performance_manager = MagicMock()

    conn.write("product.template", [7], {"name": "Tisch"}, context={"lang": "de_DE"})

    assert conn.execute_kw.call_args.args[3] == {"context": {"lang": "de_DE"}}
