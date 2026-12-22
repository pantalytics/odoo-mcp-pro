"""binary_field_set holds the shared upload slot only while bytes are in memory.

The slot (MAX_CONCURRENT_BINARY_UPLOADS for the whole process) caps memory.
Held across the connect, the access check and the record checks, three slow
Odoos blocked the tool for every other tenant. Mocked connection, no network.
"""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.downloads import sha256_digest
from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.odoo_connection import OdooConnection
from mcp_server_odoo.tools import _common, binary
from tests.test_tools_offload import _make_handler

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"p" * 16


def _connection(seen):
    conn = MagicMock(spec=OdooConnection)
    conn.is_authenticated = True

    def read(model, ids, fields=None):
        seen.append(("read", _common._BINARY_UPLOAD_SEMAPHORE._value))
        # Like Odoo: a read of only the id answers for a missing record too.
        if fields == ["id"]:
            return [{"id": i} for i in ids]
        return [{"id": 1, "display_name": "Acme"}] if ids == [1] else []

    def fields_get(model):
        seen.append(("fields_get", _common._BINARY_UPLOAD_SEMAPHORE._value))
        return {"image_1920": {"type": "image"}}

    def write(model, ids, vals):
        seen.append(("write", _common._BINARY_UPLOAD_SEMAPHORE._value))
        return True

    conn.read.side_effect = read
    conn.fields_get.side_effect = fields_get
    conn.write.side_effect = write
    return conn


@pytest.mark.asyncio
async def test_slot_is_free_during_the_checks_and_held_for_the_write(monkeypatch):
    seen = []

    async def fake_fetch(source, *, max_bytes):
        seen.append(("fetch", _common._BINARY_UPLOAD_SEMAPHORE._value))
        return PNG_BYTES

    monkeypatch.setattr(binary, "fetch_bytes", fake_fetch)
    handler, _app = _make_handler(_connection(seen))
    full = _common.MAX_CONCURRENT_BINARY_UPLOADS

    result = await handler._handle_set_binary_field_tool(
        "res.partner", 1, "image_1920", "https://example.com/a.png"
    )

    assert result["size_bytes"] == len(PNG_BYTES)
    # The caller can compare what was written with the file it meant (#238).
    assert result["sha256"] == sha256_digest(PNG_BYTES)
    assert result["sha256"] in result["message"]
    assert dict(seen) == {
        "read": full,
        "fields_get": full,
        "fetch": full - 1,
        "write": full - 1,
    }


@pytest.mark.asyncio
async def test_missing_record_is_refused_before_anything_is_downloaded(monkeypatch):
    fetched = []

    async def fake_fetch(source, *, max_bytes):
        fetched.append(source)
        return PNG_BYTES

    monkeypatch.setattr(binary, "fetch_bytes", fake_fetch)
    handler, _app = _make_handler(_connection([]))

    with pytest.raises(ValidationError, match="Record not found"):
        await handler._handle_set_binary_field_tool(
            "res.partner", 99, "image_1920", "https://example.com/a.png"
        )
    assert fetched == []
