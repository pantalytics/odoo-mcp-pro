"""report_list / report_print: Odoo's Print menu, mocked.

A fake Odoo answers the calls each version makes, so these pin which calls
go out per version (get_bindings from 16, the composer from 17,
generate_email before), what is cleaned up afterwards, and that the PDF
reaches the client and never the model. tests/test_report_print_live.py runs
the same against real Odoo 14 to 19.
"""

import base64
import json
from types import SimpleNamespace

import pytest

from mcp_server_odoo.downloads import FILES_EXTENSION, DownloadStore
from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.exceptions import OdooExecutionError
from mcp_server_odoo.tools.report_render import HELPER_TEMPLATE_NAME
from tests.test_tools_offload import _make_handler

PDF = b"%PDF-1.7\n" + b"r" * 3000
DECLARED = SimpleNamespace(
    client_capabilities=SimpleNamespace(extensions={FILES_EXTENSION: {"download": {}}})
)
REPORTS = {
    10: {"report_name": "sale.report_saleorder", "report_type": "qweb-pdf", "attachment": ""},
    11: {"report_name": "sale.report_pro_forma", "report_type": "qweb-pdf", "attachment": ""},
    12: {"report_name": "account.report_invoice", "report_type": "qweb-pdf", "attachment": "'x'"},
}
BINDINGS = {
    "report": [
        {"id": 10, "name": "Quotation / Order", "binding_view_types": "list,form"},
        {"id": 12, "name": "Invoices", "binding_view_types": "list,form"},
        {"id": 20, "name": "Labels", "binding_view_types": "list,form"},  # a wizard
        {"id": 13, "name": "Original Bills", "binding_view_types": "list"},
    ],
    "action": [{"id": 99, "name": "Share"}],
}


class FakeOdoo:
    """Just enough Odoo for the Print menu; records every call in ``calls``."""

    is_authenticated = True
    _base_url = "https://acme.odoo.com"
    uid = 7

    def __init__(self, major=17, may_delete=True, valid=None, existing_helper=None):
        self.major = major
        self.may_delete = may_delete
        self.valid = valid
        self.existing_helper = existing_helper
        self.calls = []
        self.attachments = {
            40: {"name": "S00001.pdf", "res_model": "sale.order", "res_id": 1},  # the record's own
            51: {"name": "Order - S00001.pdf", "res_model": "mail.compose.message", "res_id": 0},
            52: {"name": "extra.xml", "res_model": "mail.compose.message", "res_id": 0},
        }

    def _log(self, *call):
        self.calls.append(call)

    def get_server_version(self):
        return {"server_version_info": [self.major, 0, 0, "final", 0, ""]}

    def fields_get(self, model, attributes=None):
        if model == "mail.template":
            key = "report_template_ids" if self.major >= 17 else "report_template"
            return {key: {"type": "many2many"}}
        if model == "ir.actions.report":
            return {"group_ids" if self.major >= 19 else "groups_id": {"type": "many2many"}}
        return {"datas": {"type": "binary"}}

    def call_method(self, model, method, /, ids=None, **kwargs):
        self._log("call", model, method, ids, kwargs)
        if method == "get_bindings":
            if self.major < 16:
                raise AssertionError("get_bindings cannot cross XML-RPC before 16")
            return BINDINGS
        if method == "get_valid_action_reports":
            assert kwargs["model"] == "sale.order"
            return self.valid if self.valid is not None else ids
        if method == "generate_email":
            data = base64.b64encode(PDF).decode()
            return {"subject": "", "attachments": [["report.sale.report_saleorder.pdf", data]]}
        raise AssertionError(f"unexpected {model}.{method}")

    def search_read(self, model, domain, fields=None, **kwargs):
        self._log("search_read", model, domain)
        if domain[0][0] == "id":
            return [{"id": i, **REPORTS[i]} for i in domain[0][2] if i in REPORTS]
        return [  # Odoo 14/15: the reports bound to the model, with their groups
            {
                "id": 10,
                "name": "Quotation / Order",
                "binding_view_types": "list,form",
                "groups_id": [],
            },
            {
                "id": 11,
                "name": "PRO-FORMA Invoice",
                "binding_view_types": "list,form",
                "groups_id": [47],
            },
        ]

    def read(self, model, ids, fields=None):
        self._log("read", model, ids)
        if model == "sale.order":
            return [{"id": 1, "display_name": "S00001"}]
        if model == "res.users":
            return [{"id": 7, "groups_id": [1, 2]}]
        if model == "mail.compose.message":
            return [{"id": 77, "attachment_ids": [40, 52, 51]}]
        if model == "ir.attachment":
            data = base64.b64encode(PDF).decode()
            return [{"id": i, **self.attachments[i], "datas": data} for i in ids]
        raise AssertionError(model)

    def search(self, model, domain, **kwargs):
        self._log("search", model, domain)
        return [self.existing_helper] if self.existing_helper else []

    def check_access_rights(self, model, operation):
        return self.may_delete

    def create(self, model, values, context=None):
        self._log("create", model, values, context)
        return 30 if model == "mail.template" else 77

    def unlink(self, model, ids):
        self._log("unlink", model, ids)
        return True


def _handler(conn):
    handler, _ = _make_handler(conn)
    handler.downloads = DownloadStore("https://mcp.example.com")
    return handler


def _made(conn, kind, model):
    return [c for c in conn.calls if c[0] == kind and c[1] == model]


@pytest.mark.asyncio
async def test_the_menu_is_the_form_views_print_menu():
    result = await _handler(FakeOdoo())._handle_report_list_tool("sale.order", 1)

    menu = {e.name: e for e in result.reports}
    assert list(menu) == ["Quotation / Order", "Invoices", "Labels"]  # not the list-only one
    assert menu["Labels"].printable is False  # a window action, not a report
    assert menu["Invoices"].keeps_copy is True
    assert result.record_name == "S00001"
    assert "Share" not in result.message  # an action, not a report


@pytest.mark.asyncio
async def test_odoo_18_hides_a_report_whose_domain_excludes_the_record():
    conn = FakeOdoo(major=18, valid=[12])

    result = await _handler(conn)._handle_report_list_tool("sale.order", 1)

    assert [e.name for e in result.reports] == ["Invoices", "Labels"]
    (call,) = [c for c in conn.calls if c[0] == "call" and c[2] == "get_valid_action_reports"]
    assert call[4] == {"model": "sale.order", "record_ids": [1]}


@pytest.mark.asyncio
async def test_before_18_no_domain_check_is_asked():
    conn = FakeOdoo(major=17)

    await _handler(conn)._handle_report_list_tool("sale.order", 1)

    assert not [c for c in conn.calls if c[0] == "call" and c[2] == "get_valid_action_reports"]


@pytest.mark.asyncio
async def test_odoo_14_and_15_read_the_reports_and_apply_the_groups():
    conn = FakeOdoo(major=15)

    result = await _handler(conn)._handle_report_list_tool("sale.order", 1)

    # PRO-FORMA needs group 47, which this user lacks; get_bindings never ran.
    assert [e.name for e in result.reports] == ["Quotation / Order"]


@pytest.mark.asyncio
async def test_printing_on_17_goes_through_the_composer_and_cleans_up():
    conn = FakeOdoo(major=17)
    handler = _handler(conn)

    result = await handler._handle_report_print_tool("sale.order", 1, 10, ctx=DECLARED)

    target = result.meta[FILES_EXTENSION]["downloads"][0]
    assert target["name"] == "Order - S00001.pdf"
    assert target["mimeType"] == "application/pdf"
    assert handler.downloads.get(target["url"].rsplit("/", 1)[1]).data == PDF
    (template,) = _made(conn, "create", "mail.template")
    assert template[2] == {"name": HELPER_TEMPLATE_NAME, "report_template_ids": [[6, 0, [10]]]}
    assert template[3] == {"default_model": "sale.order"}
    (composer,) = _made(conn, "create", "mail.compose.message")
    assert composer[2]["composition_mode"] == "comment"
    assert composer[2]["res_ids"] == "[1]"
    # The loose attachments go; the record's own file (40) stays.
    assert ("unlink", "ir.attachment", [51, 52]) in conn.calls
    assert ("unlink", "mail.template", [30]) in conn.calls
    assert result.structured_content["odoo_url"] == (
        "https://acme.odoo.com/report/pdf/sale.report_saleorder/1"
    )


@pytest.mark.asyncio
async def test_printing_on_16_uses_generate_email_and_creates_no_attachment():
    conn = FakeOdoo(major=16)

    result = await _handler(conn)._handle_report_print_tool("sale.order", 1, 10, ctx=DECLARED)

    assert result.structured_content["name"] == "Quotation - Order - S00001.pdf"
    (template,) = _made(conn, "create", "mail.template")
    assert template[2] == {"name": HELPER_TEMPLATE_NAME, "report_template": 10}
    assert not _made(conn, "create", "mail.compose.message")
    assert ("unlink", "mail.template", [30]) in conn.calls


@pytest.mark.asyncio
async def test_the_pdf_never_reaches_the_model():
    result = await _handler(FakeOdoo())._handle_report_print_tool("sale.order", 1, 10, ctx=None)

    seen = " ".join(b.text for b in result.content) + json.dumps(result.structured_content)
    assert base64.b64encode(PDF).decode()[:40] not in seen
    assert result.structured_content["download_url"] in seen


@pytest.mark.asyncio
async def test_a_report_that_keeps_its_pdf_says_so():
    result = await _handler(FakeOdoo())._handle_report_print_tool("sale.order", 1, 12)

    assert "Odoo stored it there" in result.structured_content["message"]


@pytest.mark.asyncio
async def test_a_user_who_may_not_delete_templates_reuses_one():
    conn = FakeOdoo(major=14, may_delete=False, existing_helper=31)

    result = await _handler(conn)._handle_report_print_tool("sale.order", 1, 10)

    assert not _made(conn, "create", "mail.template")
    assert not _made(conn, "unlink", "mail.template")
    generate = [c for c in conn.calls if c[0] == "call" and c[2] == "generate_email"]
    assert generate[0][3] == [31]
    assert "stays under Email Templates" in result.structured_content["message"]


@pytest.mark.asyncio
async def test_the_template_goes_even_when_rendering_fails():
    conn = FakeOdoo(major=16)

    def refuse(model, method, /, ids=None, **kwargs):
        if method == "generate_email":
            raise OdooExecutionError("No original purchase document could be found.")
        return FakeOdoo.call_method(conn, model, method, ids=ids, **kwargs)

    conn.call_method = refuse
    with pytest.raises(ValidationError, match="No original purchase document"):
        await _handler(conn)._handle_report_print_tool("sale.order", 1, 10)
    assert ("unlink", "mail.template", [30]) in conn.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "report_id, message",
    [(11, "not in the Print menu"), (13, "not in the Print menu"), (20, "opens a form")],
)
async def test_only_a_printable_entry_of_this_menu_prints(report_id, message):
    conn = FakeOdoo()

    with pytest.raises(ValidationError, match=message):
        await _handler(conn)._handle_report_print_tool("sale.order", 1, report_id)
    assert not _made(conn, "create", "mail.template")


def test_an_odoo_method_may_take_an_argument_called_model():
    """`model`/`method` are positional-only, so get_valid_action_reports gets its own."""
    from unittest.mock import MagicMock

    from mcp_server_odoo.odoo_connection import OdooConnection

    conn = OdooConnection.__new__(OdooConnection)
    conn.execute_kw = MagicMock(return_value=[1])
    conn.call_method("ir.actions.report", "get_valid_action_reports", ids=[1], model="x")
    conn.execute_kw.assert_called_once_with(
        "ir.actions.report", "get_valid_action_reports", [[1]], {"model": "x"}
    )
