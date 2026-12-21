"""Every tool's hints, pinned.

Clients decide from these whether to ask before a call, and directory reviews
check them. A tool that overwrites stored values is destructive; a new tool
cannot ship without a row here.
"""

import asyncio
from unittest.mock import MagicMock

from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.server import create_fastmcp_app
from mcp_server_odoo.tools import OdooToolHandler

# name: (read_only, destructive)
EXPECTED = {
    "skill_find": (True, False),
    "skill_get": (True, False),
    "record_search": (True, False),
    "record_get": (True, False),
    "record_aggregate": (True, False),
    "record_export": (True, False),
    "model_list": (True, False),
    "resource_template_list": (True, False),
    "server_info_get": (True, False),
    "record_create": (False, False),
    "records_create": (False, False),
    "payment_register": (False, False),
    "record_update": (False, True),
    "records_update": (False, True),
    "record_import": (False, True),
    "binary_field_set": (False, True),
    "html_field_patch": (False, True),
    "file_get": (True, False),
    "report_list": (True, False),
    "report_get": (False, False),  # renders as Print does; nothing is sent
    "file_upload": (False, True),
    "file_batch_list": (True, False),
    "record_delete": (False, True),
    "records_delete": (False, True),
    "message_post": (False, True),  # sends mail, which cannot be taken back
    "method_execute": (False, True),
}


def _tools():
    app = create_fastmcp_app()
    config = OdooConfig(url="http://localhost:8069", api_key="k", database="d")
    OdooToolHandler(app, MagicMock(), MagicMock(), config)
    return asyncio.run(app.list_tools())


def test_every_tool_has_pinned_hints():
    tools = _tools()
    actual = {t.name: (t.annotations.read_only_hint, t.annotations.destructive_hint) for t in tools}
    assert actual == EXPECTED
