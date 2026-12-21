"""Updating a properties field with some keys keeps the other properties (#255)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler

FIELDS = {
    "id": {"type": "integer"},
    "name": {"type": "char"},
    "task_properties": {"type": "properties"},
}


def _props(**values):
    """The list of definitions Odoo's read returns for a properties field."""
    kinds = {"budget": "float", "owner": "many2one", "phase": "char"}
    return [
        {"name": k, "string": k.title(), "type": kinds[k], "value": v} for k, v in values.items()
    ]


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8069"
    conn.fields_get.return_value = FIELDS
    current = {
        7: _props(budget=100.0, owner=[3, "Ann"], phase="design"),
        8: _props(budget=5.0, owner=False, phase="build"),
    }

    def read(model, ids, fields=None):
        if fields == ["task_properties"]:
            return [{"id": i, "task_properties": current[i]} for i in ids if i in current]
        return [{"id": i, "name": "T", "display_name": "T"} for i in ids]

    conn.read.side_effect = read
    conn.write.return_value = True
    return conn


@pytest.fixture
def handler(connection):
    app = MagicMock()
    app.tool = MagicMock(return_value=lambda f: f)
    return OdooToolHandler(app=app, connection=connection, access_controller=MagicMock())


def _values_written(connection):
    return {call.args[1][0]: call.args[2] for call in connection.write.call_args_list}


@pytest.mark.asyncio
async def test_record_update_merges_given_keys(handler, connection):
    await handler._handle_update_record_tool(
        "project.task", 7, {"task_properties": {"phase": "review"}}
    )

    written = _values_written(connection)[7]["task_properties"]
    assert {p["name"]: p["value"] for p in written} == {
        "budget": 100.0,
        "owner": [3, "Ann"],
        "phase": "review",
    }


@pytest.mark.asyncio
async def test_list_from_record_get_is_merged_too(handler, connection):
    await handler._handle_update_record_tool(
        "project.task", 7, {"task_properties": [{"name": "budget", "value": 250.0}]}
    )

    written = _values_written(connection)[7]["task_properties"]
    assert {p["name"]: p["value"] for p in written}["budget"] == 250.0
    assert {p["name"]: p["value"] for p in written}["phase"] == "design"


@pytest.mark.asyncio
async def test_records_update_merges_per_record(handler, connection):
    await handler._handle_update_records_tool(
        "project.task", [7, 8], {"name": "X", "task_properties": {"budget": 1.0}}
    )

    written = _values_written(connection)
    assert written[7]["name"] == "X"
    assert {p["name"]: p["value"] for p in written[7]["task_properties"]}["phase"] == "design"
    assert {p["name"]: p["value"] for p in written[8]["task_properties"]}["phase"] == "build"
    assert {p["name"]: p["value"] for p in written[8]["task_properties"]}["budget"] == 1.0


@pytest.mark.asyncio
async def test_unknown_property_is_refused_before_writing(handler, connection):
    with pytest.raises(ValidationError, match="no property colour.*budget, owner, phase"):
        await handler._handle_update_record_tool(
            "project.task", 7, {"task_properties": {"colour": "red"}}
        )
    connection.write.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        False,
        [{"name": "new", "type": "char", "definition_changed": True}],
    ],
)
async def test_clear_and_definition_changes_go_as_given(handler, connection, value):
    await handler._handle_update_record_tool("project.task", 7, {"task_properties": value})

    assert _values_written(connection)[7]["task_properties"] == value


@pytest.mark.asyncio
async def test_records_update_without_properties_is_one_write(handler, connection):
    await handler._handle_update_records_tool("project.task", [7, 8], {"name": "X"})

    connection.write.assert_called_once()
    assert connection.write.call_args.args[1] == [7, 8]


@pytest.mark.asyncio
async def test_records_with_the_same_merged_value_are_written_once(handler, connection):
    connection.read.side_effect = lambda model, ids, fields=None: [
        {"id": i, "task_properties": _props(budget=1.0, phase="x"), "name": "T"} for i in ids
    ]
    await handler._handle_update_records_tool(
        "project.task", [7, 8, 9], {"task_properties": {"phase": "y"}}
    )

    connection.write.assert_called_once()
    assert connection.write.call_args.args[1] == [7, 8, 9]


@pytest.mark.asyncio
async def test_a_missing_record_is_refused_before_any_write(handler, connection):
    with pytest.raises(ValidationError, match=r"\[99\].*Nothing was written"):
        await handler._handle_update_records_tool(
            "project.task", [7, 99], {"task_properties": {"phase": "y"}}
        )
    connection.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_later_group_failing_names_what_was_written(handler, connection):
    connection.write.side_effect = [True, RuntimeError("boom")]

    with pytest.raises(ValidationError, match=r"\[7\] were updated, \[8\] were not.*[Bb]oom"):
        await handler._handle_update_records_tool(
            "project.task", [7, 8], {"task_properties": {"phase": "y"}}
        )
