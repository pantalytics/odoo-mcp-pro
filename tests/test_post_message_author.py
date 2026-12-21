"""message_post with author_id: the caller picks the partner it posts as (#258)."""

from __future__ import annotations

from unittest.mock import MagicMock, Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.odoo_connection import OdooConnection
from mcp_server_odoo.tools import OdooToolHandler
from tests.helpers.json2_fixtures import (  # noqa: F401
    _ok_response,
    connected_json2,
    json2_config,
)


@pytest.fixture
def connection():
    conn = Mock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8169"
    conn.read.side_effect = [
        [{"id": 7, "display_name": "Acme"}],
        [{"subtype_id": [1, "Discussions"], "attachment_ids": []}],
    ]
    conn.fields_get.return_value = {}
    conn.call_method.return_value = 42
    conn.search_read.return_value = []
    return conn


@pytest.fixture
def handler(connection):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
    config = Mock()
    config.url = "http://localhost:8169"
    return OdooToolHandler(app, connection, Mock(), config)


@pytest.mark.asyncio
async def test_author_id_goes_to_message_post(handler, connection):
    result = await handler._handle_post_message_tool(
        model="res.partner", record_id=7, body="<p>hi</p>", author_id=15
    )

    assert result["success"] is True
    assert connection.call_method.call_args.kwargs["author_id"] == 15


@pytest.mark.asyncio
async def test_no_author_id_leaves_odoo_default(handler, connection):
    await handler._handle_post_message_tool(model="res.partner", record_id=7, body="<p>hi</p>")

    assert "author_id" not in connection.call_method.call_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["Rutger", True, [15, "Bot"]])
async def test_author_id_must_be_an_id(handler, connection, bad):
    with pytest.raises(ValidationError, match="author_id"):
        await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body="<p>hi</p>", author_id=bad
        )
    connection.call_method.assert_not_called()


def test_json2_sends_author_id_in_the_body(connected_json2):  # noqa: F811
    conn, client = connected_json2
    client.post.return_value = _ok_response(42)

    conn.call_method("res.partner", "message_post", ids=[7], body="<p>hi</p>", author_id=15)

    body = client.post.call_args[1]["json"]
    assert body["ids"] == [7]
    assert body["author_id"] == 15


def test_xmlrpc_sends_author_id_as_a_keyword():
    conn = OdooConnection.__new__(OdooConnection)
    conn.execute_kw = MagicMock(return_value=42)

    conn.call_method("res.partner", "message_post", ids=[7], body="<p>hi</p>", author_id=15)

    conn.execute_kw.assert_called_once_with(
        "res.partner", "message_post", [[7]], {"body": "<p>hi</p>", "author_id": 15}
    )
