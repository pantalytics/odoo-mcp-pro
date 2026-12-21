"""Write tools turn ISO 8601 dates and datetimes into Odoo's own format (#254)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.write_values import as_odoo_date, as_odoo_datetime, normalize_temporal

FIELDS = {
    "id": {"type": "integer"},
    "name": {"type": "char"},
    "date_deadline": {"type": "date"},
    "date_start": {"type": "datetime"},
    "note": {"type": "char"},
}


@pytest.mark.parametrize(
    "given, sent",
    [
        ("2026-12-17T17:00:00", "2026-12-17 17:00:00"),
        ("2026-12-17T17:00:00Z", "2026-12-17 17:00:00"),
        ("2026-09-15T16:00:00+00:00", "2026-09-15 16:00:00"),
        ("2026-09-15T18:00:00+02:00", "2026-09-15 16:00:00"),
        ("2026-01-01T00:30:00+01:00", "2025-12-31 23:30:00"),
        ("2026-12-17T17:00:00.123Z", "2026-12-17 17:00:00"),
        ("2026-12-17T17:00:00.1234567-05:00", "2026-12-17 22:00:00"),
        ("2026-12-17 17:00:00", "2026-12-17 17:00:00"),
        ("2026-12-17T17:00", "2026-12-17 17:00:00"),
    ],
)
def test_datetime_values_become_utc_server_format(given, sent):
    assert as_odoo_datetime(given) == sent


@pytest.mark.parametrize("given", ["2026-12-17", "next tuesday", "", False, None, 1734451200])
def test_datetime_values_that_do_not_parse_stay(given):
    assert as_odoo_datetime(given) == given


@pytest.mark.parametrize(
    "given, sent",
    [
        ("2026-12-17", "2026-12-17"),
        ("2026-12-17T17:00:00", "2026-12-17"),
        ("2026-12-17T23:30:00+02:00", "2026-12-17"),
        ("2026-12-17T00:00:00Z", "2026-12-17"),
        ("17/12/2026", "17/12/2026"),
        (False, False),
    ],
)
def test_date_values_are_cut_to_the_date(given, sent):
    assert as_odoo_date(given) == sent


def test_only_date_and_datetime_fields_are_touched():
    values = {"name": "2026-12-17T17:00:00Z", "date_start": "2026-12-17T17:00:00Z", "x": 1}
    assert normalize_temporal(FIELDS, values) == {
        "name": "2026-12-17T17:00:00Z",
        "date_start": "2026-12-17 17:00:00",
        "x": 1,
    }


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8069"
    conn.fields_get.return_value = FIELDS
    conn.read.return_value = [{"id": 7, "name": "X", "display_name": "X"}]
    conn.create.return_value = 7
    conn.create_bulk.return_value = [7, 8]
    conn.write.return_value = True
    return conn


@pytest.fixture
def handler(connection):
    app = MagicMock()
    app.tool = MagicMock(return_value=lambda f: f)
    return OdooToolHandler(app=app, connection=connection, access_controller=MagicMock())


ISO = {"date_start": "2026-12-17T18:00:00+01:00", "date_deadline": "2026-12-20T09:00:00Z"}
SENT = {"date_start": "2026-12-17 17:00:00", "date_deadline": "2026-12-20"}


@pytest.mark.asyncio
async def test_record_create(handler, connection):
    await handler._handle_create_record_tool("project.task", {"name": "T", **ISO})
    assert connection.create.call_args.args[1] == {"name": "T", **SENT}


@pytest.mark.asyncio
async def test_record_update(handler, connection):
    await handler._handle_update_record_tool("project.task", 7, dict(ISO))
    assert connection.write.call_args.args[2] == SENT


@pytest.mark.asyncio
async def test_records_create(handler, connection):
    await handler._handle_create_records_tool("project.task", [dict(ISO), {"name": "B"}])
    assert connection.create_bulk.call_args.args[1] == [SENT, {"name": "B"}]


@pytest.mark.asyncio
async def test_records_update(handler, connection):
    await handler._handle_update_records_tool("project.task", [7, 8], dict(ISO))
    assert connection.write.call_args.args[2] == SENT


@pytest.mark.asyncio
async def test_unknown_field_types_go_as_given_when_fields_cannot_be_read(handler, connection):
    connection.fields_get.side_effect = RuntimeError("down")
    await handler._handle_create_records_tool("project.task", [dict(ISO)])
    assert connection.create_bulk.call_args.args[1] == [ISO]


PO_FIELDS = {
    "date_order": {"type": "datetime"},
    "order_line": {"type": "one2many", "relation": "purchase.order.line"},
    "tag_ids": {"type": "many2many", "relation": "res.partner.category"},
}
POL_FIELDS = {
    "name": {"type": "char"},
    "date_planned": {"type": "datetime"},
}


@pytest.mark.asyncio
async def test_dates_inside_line_commands_are_converted(handler, connection):
    connection.fields_get.side_effect = lambda model, *a, **k: {
        "purchase.order": PO_FIELDS,
        "purchase.order.line": POL_FIELDS,
    }.get(model, {})

    await handler._handle_create_record_tool(
        "purchase.order",
        {
            "date_order": "2026-12-17T09:00:00Z",
            "order_line": [
                [0, 0, {"name": "Desk", "date_planned": "2026-12-20T10:00:00+01:00"}],
                (1, 5, {"date_planned": "2026-12-21T08:00:00Z"}),
                [4, 6, 0],
            ],
            "tag_ids": [[6, 0, [1, 2]]],
        },
    )

    sent = connection.create.call_args.args[1]
    assert sent["date_order"] == "2026-12-17 09:00:00"
    assert sent["order_line"] == [
        [0, 0, {"name": "Desk", "date_planned": "2026-12-20 09:00:00"}],
        [1, 5, {"date_planned": "2026-12-21 08:00:00"}],
        [4, 6, 0],
    ]
    assert sent["tag_ids"] == [[6, 0, [1, 2]]]
