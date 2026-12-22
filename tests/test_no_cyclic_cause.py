"""No tool error may carry a loop in its ``__cause__`` or ``__context__`` chain.

On 2026-12-21 the hosted server's event loop spun for five hours walking a
``__cause__`` chain that pointed back to itself: report_get raised a
ValidationError ``from`` that same error (``_as_tool_error`` handed it back
unchanged). Every walker of a chain (the admin's firewall hint, a logger, a
tracer) then loops. This runs every registered tool against an Odoo that
fails in each way the connection layer fails, and against one that finds
nothing (which makes the tools raise their own ValidationErrors), twice in a
row on the same connection, and checks every chain ends.
"""

import socket
from unittest.mock import MagicMock

import pytest
from mcp.server import MCPServer

from mcp_server_odoo.access_control import AccessController
from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.exceptions import (
    BLOCKED,
    OdooConnectionError,
    OdooExecutionError,
    OdooTimeoutError,
)
from mcp_server_odoo.tools import OdooToolHandler

FAILURES = {
    "timeout": lambda: OdooTimeoutError("Operation timeout after 30 seconds"),
    "refused": lambda: OdooConnectionError(
        "Connection failed: Odoo at https://odoo.example did not answer "
        "(the connection was refused); it may be stopped or restarting."
    ),
    "blocked": lambda: OdooExecutionError(
        "Blocked: a firewall refused the request", error_type=BLOCKED, status_code=403
    ),
    "odoo_error": lambda: OdooExecutionError(
        "ValidationError: bad value", error_type="ValidationError", status_code=422
    ),
    "generic": lambda: RuntimeError("boom"),
    "socket": lambda: socket.timeout("timed out"),
}


class FakeOdoo:
    """Every method raises (``fail``), raises one stored error (``same``), or
    finds nothing (``fail=None``)."""

    is_authenticated = True
    uid = 2
    api_version = "json2"
    database = "db"
    url = _base_url = "https://odoo.example"

    def __init__(self, fail=None, same=False):
        self._fail = fail
        self._stored = fail() if fail and same else None

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args, **kwargs):
            if self._stored is not None:
                raise self._stored
            if self._fail is not None:
                raise self._fail()
            return []

        return call


def loop_in(exc: BaseException):
    """The attribute whose chain loops, or None."""
    for attr in ("__cause__", "__context__"):
        seen, link = set(), exc
        while link is not None:
            if id(link) in seen:
                return attr
            seen.add(id(link))
            link = getattr(link, attr)
    return None


def _argument(name: str, spec: dict):
    for option in spec.get("anyOf", []):
        if option.get("type") != "null":
            return _argument(name, option)
    if name == "model":
        return "res.partner"
    if "enum" in spec:
        return spec["enum"][0]
    return {
        "string": "x",
        "integer": 1,
        "number": 1,
        "boolean": False,
        "array": [],
        "object": {"name": "x"},
    }.get(spec.get("type"), "x")


def _arguments(tool) -> dict:
    schema = tool.input_schema
    props = schema.get("properties", {})
    return {name: _argument(name, props.get(name, {})) for name in schema.get("required", [])}


def _modes():
    yield "nothing found", lambda: FakeOdoo()
    for kind, make in FAILURES.items():
        yield kind, lambda make=make: FakeOdoo(make)
        yield f"{kind}, one stored error", lambda make=make: FakeOdoo(make, same=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, connection", list(_modes()), ids=[m for m, _ in _modes()])
async def test_no_tool_error_chain_loops(mode, connection):
    conn = connection()
    app = MCPServer("test")
    config = OdooConfig(url="https://odoo.example", api_key="k", database="db")
    OdooToolHandler(app, conn, MagicMock(spec=AccessController), config)
    tools = await app.list_tools()
    assert len(tools) > 10

    loops = []
    for tool in tools:
        for attempt in (1, 2):
            try:
                await app.call_tool(tool.name, _arguments(tool))
            except Exception as exc:  # noqa: BLE001 - every failure is checked
                attr = loop_in(exc)
                if attr:
                    loops.append(f"{tool.name} (call {attempt}): {attr} loops")
    assert loops == []


def test_loop_in_sees_a_loop():
    own = ValueError("own")
    own.__cause__ = own
    assert loop_in(own) == "__cause__"
    assert loop_in(ValueError("fine")) is None
