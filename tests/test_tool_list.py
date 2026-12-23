"""tools/list is served slim: no titles, no null branches, no output schemas."""

import json

import pytest
from mcp.server import MCPServer

from mcp_server_odoo.server import create_fastmcp_app
from mcp_server_odoo.tool_list import slim_schema, slim_tool_json, slim_tool_list


def test_titles_go_but_a_property_called_title_stays():
    schema = {
        "title": "Args",
        "type": "object",
        "properties": {
            "title": {"title": "Title", "type": "string"},
            "tags": {"title": "Tags", "type": "array", "items": {"title": "Tag", "type": "string"}},
        },
        "required": ["title", "tags"],
    }

    assert slim_schema(schema) == {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["title", "tags"],
    }


def test_an_optional_argument_loses_its_null_branch():
    schema = {
        "type": "object",
        "properties": {
            "limit": {
                "anyOf": [{"type": "integer"}, {"type": "null"}],
                "default": None,
                "description": "How many.",
            }
        },
    }

    assert slim_schema(schema)["properties"]["limit"] == {
        "type": "integer",
        "description": "How many.",
    }


@pytest.mark.parametrize(
    "prop",
    [
        # required: null is a real answer the caller must be able to give
        {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        # a default that is not null
        {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": 5},
        # two real types
        {"anyOf": [{"type": "integer"}, {"type": "string"}, {"type": "null"}], "default": None},
        # the files extension writes an optional file this way on purpose
        {"anyOf": [{"type": "object", "x-mcp-file": {}}, {"type": "null"}], "default": None},
    ],
)
def test_null_branches_that_mean_something_stay(prop):
    schema = {"type": "object", "properties": {"x": prop}, "required": []}
    if "default" not in prop:
        schema["required"] = ["x"]

    assert slim_schema(schema)["properties"]["x"]["anyOf"] == prop["anyOf"]


def test_data_inside_a_schema_is_not_touched():
    schema = {"type": "object", "default": {"title": "kept"}, "enum": [{"title": "kept"}]}

    assert slim_schema(schema) == schema


@pytest.mark.asyncio
async def test_the_listed_tool_is_slim_and_still_takes_null():
    app = MCPServer(name="t")

    @app.tool()
    def pick(model: str, limit: int | None = None) -> dict:
        return {"model": model, "limit": limit}

    slim_tool_list(app)
    slim_tool_list(app)  # twice wraps once
    [tool] = await app.list_tools()

    assert tool.output_schema is None
    assert "title" not in json.dumps(tool.input_schema)
    assert tool.input_schema["properties"]["limit"] == {"type": "integer"}
    result = await app.call_tool("pick", {"model": "res.partner", "limit": None})
    assert not result.is_error
    assert json.loads(result.content[0].text) == {"model": "res.partner", "limit": None}


@pytest.mark.asyncio
async def test_the_server_serves_its_tools_slim():
    app = create_fastmcp_app()

    tools = await app.list_tools()

    assert tools
    assert all(t.output_schema is None for t in tools)


def test_a_forwarded_tool_is_slimmed_the_same_way():
    tool = {
        "name": "migrate_status",
        "description": "Where a job is.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job": {
                    "title": "Job",
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "default": None,
                }
            },
        },
        "outputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True},
    }

    assert slim_tool_json(tool) == {
        "name": "migrate_status",
        "description": "Where a job is.",
        "inputSchema": {"type": "object", "properties": {"job": {"type": "string"}}},
        "annotations": {"readOnlyHint": True},
    }


@pytest.mark.asyncio
async def test_a_docstring_is_listed_without_its_indentation():
    app = MCPServer(name="t")

    @app.tool()
    def ping() -> str:
        """First line.

        Second paragraph.
        """
        return "pong"

    slim_tool_list(app)
    [tool] = await app.list_tools()

    assert tool.description == "First line.\n\nSecond paragraph."
