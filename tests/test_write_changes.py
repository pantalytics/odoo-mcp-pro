"""record_update and records_update say what the write changed (#256)."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.schemas import BulkUpdateResult, UpdateResult
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.write_changes import MAX_CHANGES, MAX_VALUE_CHARS, changes, describe

FIELDS = {
    "id": {"type": "integer"},
    "name": {"type": "char"},
    "display_name": {"type": "char"},
    "description": {"type": "html"},
    "stage_id": {"type": "many2one", "relation": "project.task.type"},
    "image_1920": {"type": "image"},
    "priority": {"type": "selection"},
}


class _Odoo:
    """Records in a dict; write changes them, read returns what is there."""

    def __init__(self, rows, on_write=None):
        self.rows = rows
        self.on_write = on_write
        self.is_authenticated = True
        self._base_url = "http://odoo"
        self.read_calls = []
        self.fields_get = Mock(return_value=FIELDS)
        self.write = Mock(side_effect=self._write)
        self.read = Mock(side_effect=self._read)

    def _read(self, model, ids, fields):
        self.read_calls.append(list(fields))
        return [{"id": i, **{f: self.rows[i].get(f) for f in fields if f != "id"}} for i in ids]

    def _write(self, model, ids, values, context=None):
        for i in ids:
            self.rows[i].update(values if self.on_write is None else self.on_write(values))
        return True


def _handler(conn):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
    access = Mock()
    return OdooToolHandler(app, conn, access, Mock(url="http://odoo"))


@pytest.mark.asyncio
async def test_record_update_lists_old_and_new():
    conn = _Odoo({5: {"name": "Old", "display_name": "Old", "priority": "0"}})
    result = await _handler(conn)._handle_update_record_tool(
        "project.task", 5, {"name": "New", "priority": "0"}
    )
    # priority did not move, so it is not listed
    assert result["changes"] == [{"id": 5, "field": "name", "old": "Old", "new": "New"}]
    assert "Changed: name." in result["message"]
    assert set(result["record"]) == {"id", "name", "display_name"}
    UpdateResult(**result)


@pytest.mark.asyncio
async def test_a_write_odoo_ignored_says_nothing_changed():
    conn = _Odoo({5: {"name": "Same", "display_name": "Same"}}, on_write=lambda v: {})
    result = await _handler(conn)._handle_update_record_tool("project.task", 5, {"name": "Other"})
    assert result["changes"] == []
    assert "None of the written fields changed value." in result["message"]


@pytest.mark.asyncio
async def test_html_is_summarized_and_binary_never_read():
    conn = _Odoo({5: {"display_name": "T", "description": "<p>a</p>", "image_1920": "QUJD"}})
    result = await _handler(conn)._handle_update_record_tool(
        "project.task", 5, {"description": "<p>much longer</p>", "image_1920": "REVG"}
    )
    assert result["changes"] == [
        {"id": 5, "field": "description", "summary": "changed (18 characters)"}
    ]
    assert all("image_1920" not in fields for fields in conn.read_calls)


@pytest.mark.asyncio
async def test_records_update_one_read_before_and_after():
    conn = _Odoo(
        {
            1: {"stage_id": [3, "New"]},
            2: {"stage_id": [4, "Done"]},
        },
        on_write=lambda v: {"stage_id": [4, "Done"]},
    )
    result = await _handler(conn)._handle_update_records_tool(
        "project.task", [1, 2], {"stage_id": 4}
    )
    assert conn.read.call_count == 2
    assert conn.read_calls == [["stage_id"], ["stage_id"]]
    # record 2 was already there
    assert result["changes"] == [
        {"id": 1, "field": "stage_id", "old": [3, "New"], "new": [4, "Done"]}
    ]
    BulkUpdateResult(**result)


@pytest.mark.asyncio
async def test_a_failing_read_never_fails_the_write():
    conn = _Odoo({1: {"name": "x"}})
    conn.read = Mock(side_effect=RuntimeError("boom"))
    result = await _handler(conn)._handle_update_records_tool("project.task", [1], {"name": "y"})
    assert result["success"] is True
    assert "changes" not in result
    conn.write.assert_called_once()


def test_long_values_are_cut():
    types = {"name": "char", "tag_ids": "many2many"}
    before = {1: {"id": 1, "name": "a", "tag_ids": []}}
    after = {1: {"id": 1, "name": "b" * 500, "tag_ids": list(range(200))}}
    entries, omitted = changes(before, after, types, [1])
    assert omitted == 0
    for entry in entries:
        assert len(entry["new"]) == MAX_VALUE_CHARS
        assert entry["new"].endswith("...")


def test_many_changes_are_counted_not_listed():
    types = {"name": "char"}
    ids = list(range(MAX_CHANGES + 7))
    before = {i: {"id": i, "name": "a"} for i in ids}
    after = {i: {"id": i, "name": "b"} for i in ids}
    extra, note = describe(changes(before, after, types, ids))
    assert len(extra["changes"]) == MAX_CHANGES
    assert extra["changes_omitted"] == 7
    assert "7 more changes not listed" in note


@pytest.mark.asyncio
async def test_link_commands_and_inverse_fields_are_not_compared():
    fields = {
        **FIELDS,
        "tag_ids": {"type": "many2many", "relation": "project.tags"},
        "password": {"type": "char", "store": False},
    }
    conn = _Odoo({5: {"display_name": "T", "tag_ids": [1], "password": False}})
    conn.fields_get = Mock(return_value=fields)
    result = await _handler(conn)._handle_update_record_tool(
        "project.task", 5, {"tag_ids": [[4, 9]], "password": "secret"}
    )
    assert "changes" not in result
    assert "None of" not in result["message"]
    assert "Not compared: tag_ids, password." in result["message"]
    assert all("password" not in f and "tag_ids" not in f for f in conn.read_calls)


@pytest.mark.asyncio
async def test_a_full_replace_of_a_link_list_is_compared():
    conn = _Odoo({5: {"display_name": "T", "name": "a", "tag_ids": [1]}})
    conn.fields_get = Mock(return_value={**FIELDS, "tag_ids": {"type": "many2many"}})
    result = await _handler(conn)._handle_update_record_tool(
        "project.task", 5, {"tag_ids": [[6, 0, [2, 3]]], "name": "a"}
    )
    assert result["changes"] == [{"id": 5, "field": "tag_ids", "old": [1], "new": [[6, 0, [2, 3]]]}]


@pytest.mark.asyncio
async def test_a_write_in_a_company_context_is_not_compared(monkeypatch):
    from mcp_server_odoo.tools import bulk

    async def company(*args, **kwargs):
        return {"allowed_company_ids": [2]}

    monkeypatch.setattr(bulk, "write_company_context", company)
    conn = _Odoo({1: {"name": "x"}})
    result = await _handler(conn)._handle_update_records_tool("project.task", [1], {"name": "y"})
    assert "changes" not in result
    assert "not compared" in result["message"]
    assert conn.read_calls == []


@pytest.mark.asyncio
async def test_a_field_that_cannot_be_read_never_blocks_record_update():
    conn = _Odoo({5: {"display_name": "T", "name": "a"}})
    real = conn._read

    def read(model, ids, fields):
        if fields == ["name"]:
            raise RuntimeError("AccessError on name")
        return real(model, ids, fields)

    conn.read = Mock(side_effect=read)
    result = await _handler(conn)._handle_update_record_tool("project.task", 5, {"name": "b"})
    assert result["success"] is True
    conn.write.assert_called_once()
