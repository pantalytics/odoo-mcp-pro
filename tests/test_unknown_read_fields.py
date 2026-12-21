"""A read with a field name the model lacks leaves it out and says so (#204)."""

# ruff: noqa: F811 -- fixture parameters intentionally shadow imported fixtures

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server_odoo.exceptions import OdooExecutionError
from tests.helpers.tool_fixtures import (  # noqa: F401
    handler,
    mock_access_controller,
    mock_app,
    mock_connection,
    valid_config,
)

ORDER_FIELDS = {
    "name": {"type": "char"},
    "partner_id": {"type": "many2one"},
    "amount_total": {"type": "monetary"},
    "require_signature": {"type": "boolean"},
}


@pytest.mark.asyncio
async def test_record_get_reads_the_rest(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.read.return_value = [{"id": 3, "name": "S003"}]

    result = await mock_app._tools["record_get"](
        model="sale.order", record_id=3, fields=["name", "require_payment", "id"]
    )

    mock_connection.read.assert_called_once_with("sale.order", [3], ["name", "id"])
    assert result.record["name"] == "S003"
    assert result.warnings == [
        "Left out 'require_payment': sale.order has no such field "
        "(did you mean require_signature?)."
    ]


@pytest.mark.asyncio
async def test_only_unknown_fields_is_refused_not_read_whole(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS

    with pytest.raises(ToolError, match="None of the fields.*require_payment"):
        await mock_app._tools["record_get"](
            model="sale.order", record_id=3, fields=["require_payment"]
        )
    mock_connection.read.assert_not_called()


@pytest.mark.asyncio
async def test_a_field_added_since_the_cache_is_kept(handler, mock_connection, mock_app):
    fresh = {**ORDER_FIELDS, "x_studio_rank": {"type": "integer"}}
    mock_connection.fields_get.side_effect = [ORDER_FIELDS, fresh, fresh]
    mock_connection.read.return_value = [{"id": 3, "x_studio_rank": 2}]

    result = await mock_app._tools["record_get"](
        model="sale.order", record_id=3, fields=["x_studio_rank"]
    )

    mock_connection.forget_fields.assert_called_once_with("sale.order")
    mock_connection.read.assert_called_once_with("sale.order", [3], ["x_studio_rank"])
    assert result.warnings is None


@pytest.mark.asyncio
async def test_search_with_known_fields_has_no_warnings(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.search_count.return_value = 1
    mock_connection.search.return_value = [3]
    mock_connection.read.return_value = [{"id": 3, "name": "S003"}]

    result = await mock_app._tools["record_search"](model="sale.order", fields=["name"])

    assert result.warnings is None


@pytest.mark.asyncio
async def test_unknown_name_in_a_domain_still_fails(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.search_count.side_effect = OdooExecutionError(
        "ValueError: Invalid field 'state_x' on model 'sale.order'", error_type="ValueError"
    )

    with pytest.raises(ToolError, match="has no field state_x"):
        await mock_app._tools["record_search"](
            model="sale.order", domain=[["state_x", "=", "sale"]], fields=["name"]
        )
    mock_connection.search.assert_not_called()


@pytest.mark.asyncio
async def test_aggregate_leaves_out_a_total_but_not_a_groupby(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.read_group.return_value = [{"partner_id": [1, "Acme"], "__count": 2}]

    result = await mock_app._tools["record_aggregate"](
        model="sale.order",
        groupby=["partner_id"],
        aggregates=["amount_total:sum", "amount_untaxed_x:sum"],
    )

    args = mock_connection.read_group.call_args.args
    assert args[2] == ["partner_id"]
    assert args[3] == ["amount_total:sum"]
    assert "'amount_untaxed_x'" in result.warnings[0]


@pytest.mark.asyncio
async def test_aggregate_with_only_unknown_totals_still_counts(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.read_group.return_value = [{"__count": 4}]

    result = await mock_app._tools["record_aggregate"](
        model="sale.order", aggregates=["amount_x:sum"]
    )

    assert mock_connection.read_group.call_args.args[3] == []
    assert result.groups == [{"__count": 4}]
    assert len(result.warnings) == 1


@pytest.mark.asyncio
async def test_fields_unreadable_means_everything_goes_to_odoo(handler, mock_connection, mock_app):
    mock_connection.fields_get.side_effect = RuntimeError("down")
    mock_connection.read.return_value = [{"id": 3}]

    await mock_app._tools["record_get"](model="sale.order", record_id=3, fields=["whatever"])

    mock_connection.read.assert_called_once_with("sale.order", [3], ["whatever"])


@pytest.mark.asyncio
async def test_order_on_a_dropped_total_is_left_out(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.read_group.return_value = [{"__count": 4}]

    result = await mock_app._tools["record_aggregate"](
        model="sale.order", aggregates=["amount_totl:sum"], order="amount_totl desc"
    )

    call = mock_connection.read_group.call_args
    assert call.args[3] == []
    assert call.kwargs["order"] is None
    text = " ".join(result.warnings)
    assert "'amount_totl'" in text and "did you mean amount_total" in text
    assert "Left out order 'amount_totl'" in text


@pytest.mark.asyncio
async def test_order_on_a_kept_total_is_normalized(handler, mock_connection, mock_app):
    mock_connection.fields_get.return_value = ORDER_FIELDS
    mock_connection.read_group.return_value = []

    result = await mock_app._tools["record_aggregate"](
        model="sale.order",
        groupby=["partner_id"],
        aggregates=["amount_total:sum", "amount_x:sum"],
        order="amount_total desc, count",
    )

    assert mock_connection.read_group.call_args.kwargs["order"] == (
        "amount_total:sum desc, __count"
    )
    assert len(result.warnings) == 1
