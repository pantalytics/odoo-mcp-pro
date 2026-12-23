# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Pantalytics B.V.
"""The tool list as a client receives it: what a model needs, nothing more.

Every ``tools/list`` answer is read in full by the client on each connect, and
the Claude directory refuses a server whose list passes 250 KB. Three things
pydantic adds to every schema cost bytes and tell a model nothing:

- ``title`` on every property ("Model" for a field called ``model``);
- ``anyOf: [X, {"type": "null"}]`` with ``default: null`` for every optional
  argument, which also nests each one a level deeper than it needs to be
  (except an optional file, which the files extension writes that way);
- ``outputSchema``. The result still carries ``structuredContent`` and the same
  JSON as text; only the advance description of its shape is left out.

A description is also dedented: before Python 3.13 a docstring keeps its
source indentation, and the SDK sends it as it is.

``slim_tool_list`` takes those out of the list. It changes no tool: arguments
are validated against the full schema the tool was registered with, so a client
that still sends ``null`` for an optional argument is accepted as before.
"""

from __future__ import annotations

import inspect
from typing import Any

from mcp.types import Tool

# Keys whose value is a schema, or a dict / list of schemas. Everything else in
# a schema (default, const, enum, examples, x-...) is data and is left alone.
_SCHEMA_DICTS = ("properties", "$defs", "definitions", "patternProperties")
_SCHEMA_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SCHEMA_VALUES = ("items", "additionalProperties", "not", "contains")
_NULL = {"type": "null"}


def slim_schema(schema: Any, *, optional: bool = False) -> Any:
    """``schema`` without titles, and without the null branch of an optional value."""
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in _SCHEMA_DICTS and isinstance(value, dict):
            required = set(schema.get("required", ())) if key == "properties" else set()
            out[key] = {
                name: slim_schema(sub, optional=key == "properties" and name not in required)
                for name, sub in value.items()
            }
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            out[key] = [slim_schema(sub) for sub in value]
        elif key in _SCHEMA_VALUES:
            out[key] = slim_schema(value)
        else:
            out[key] = value
    return _drop_null_branch(out) if optional else out


def _drop_null_branch(schema: dict[str, Any]) -> dict[str, Any]:
    """An optional argument that defaults to null: say only what it is when given."""
    branches = schema.get("anyOf")
    if schema.get("default", ...) is not None or not isinstance(branches, list):
        return schema
    rest = [b for b in branches if b != _NULL]
    if len(rest) != 1 or len(rest) == len(branches) or not isinstance(rest[0], dict):
        return schema
    # The files extension documents an optional file as anyOf [file, null], and
    # clients look for x-mcp-file inside it: that one stays as written.
    if "x-mcp-file" in rest[0]:
        return schema
    merged = {k: v for k, v in schema.items() if k not in ("anyOf", "default")}
    for key, value in rest[0].items():
        merged.setdefault(key, value)
    return merged


def slim_tool(tool: Tool) -> Tool:
    update: dict[str, Any] = {"input_schema": slim_schema(tool.input_schema), "output_schema": None}
    if tool.description:
        # A docstring's source indentation, sent verbatim before Python 3.13.
        update["description"] = inspect.cleandoc(tool.description)
    return tool.model_copy(update=update)


def slim_tool_json(tool: dict[str, Any]) -> dict[str, Any]:
    """``slim_tool`` for a tool as JSON, as a proxy receives it from another server."""
    out = {k: v for k, v in tool.items() if k != "outputSchema"}
    if isinstance(out.get("description"), str):
        out["description"] = inspect.cleandoc(out["description"])
    if isinstance(out.get("inputSchema"), dict):
        out["inputSchema"] = slim_schema(out["inputSchema"])
    return out


def slim_tool_list(app: Any) -> None:
    """Serve ``app``'s tools/list slimmed. Wraps ``app.list_tools`` once."""
    inner = app.list_tools
    if getattr(inner, "_slimmed", False):
        return

    async def list_tools() -> list[Tool]:
        return [slim_tool(t) for t in await inner()]

    list_tools._slimmed = True  # type: ignore[attr-defined]
    app.list_tools = list_tools
