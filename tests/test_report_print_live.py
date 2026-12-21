"""report_list / report_print against a real Odoo: the Print menu and its PDFs.

Run by `scripts/live_suite.sh <series>` (Odoo in Docker with sale_management
and account, demo data). Mocks cannot show what each Odoo answers for
get_bindings, the composer's attachments or generate_email; this does, and
it checks the promise that matters most: printing changes nothing on the
record and posts nothing in its chatter.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.downloads import DownloadStore
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.report_render import HELPER_TEMPLATE_NAME

from .conftest import live_connection

pytestmark = [pytest.mark.integration, pytest.mark.odoo_required]


@pytest.fixture(scope="module")
def live():
    config = OdooConfig.from_env()
    conn = live_connection(config)
    conn.connect()
    conn.authenticate()
    handler = OdooToolHandler(MagicMock(), conn, MagicMock(), config)
    handler.downloads = DownloadStore("https://mcp.example.com")
    order = conn.search("sale.order", [], limit=1)
    if not order:
        pytest.skip("needs a sale.order (sale_management with demo data)")
    return handler, conn, order[0]


def _state(conn, model, record_id):
    return (
        conn.read(model, [record_id], ["write_date"])[0]["write_date"],
        conn.search_count("mail.message", [["model", "=", model], ["res_id", "=", record_id]]),
        conn.search_count("ir.attachment", [["res_model", "=", model], ["res_id", "=", record_id]]),
    )


@pytest.mark.asyncio
async def test_the_menu_names_the_sale_order_reports(live):
    handler, _conn, order = live

    result = await handler._handle_report_list_tool("sale.order", order)

    names = [r.name for r in result.reports]
    assert "Quotation / Order" in names
    assert all(r.printable for r in result.reports if r.name == "Quotation / Order")


@pytest.mark.asyncio
async def test_printing_a_quotation_changes_nothing_on_it(live):
    handler, conn, order = live
    menu = await handler._handle_report_list_tool("sale.order", order)
    report = next(r for r in menu.reports if r.name == "Quotation / Order")
    before = _state(conn, "sale.order", order)
    helpers_before = conn.search("mail.template", [["name", "=", HELPER_TEMPLATE_NAME]])

    result = await handler._handle_report_print_tool("sale.order", order, report.report_id)

    token = result.structured_content["download_url"].rsplit("/", 1)[1]
    assert handler.downloads.get(token).data.startswith(b"%PDF-")
    assert result.structured_content["name"].endswith(".pdf")
    assert _state(conn, "sale.order", order) == before
    helpers = conn.search("mail.template", [["name", "=", HELPER_TEMPLATE_NAME]])
    if conn.check_access_rights("mail.template", "unlink"):
        assert helpers == helpers_before  # made and deleted again
    else:  # Odoo 14: a user may make a template, not delete one; it is reused
        await handler._handle_report_print_tool("sale.order", order, report.report_id)
        mine = [["name", "=", HELPER_TEMPLATE_NAME], ["report_template", "=", report.report_id]]
        assert len(conn.search("mail.template", mine)) == 1  # one per report, not per print
        assert "stays under Email Templates" in result.structured_content["message"]
    assert not conn.search(
        "ir.attachment", [["res_model", "=", "mail.compose.message"], ["res_id", "=", 0]]
    )


@pytest.mark.asyncio
async def test_a_report_of_another_model_is_refused(live):
    handler, conn, order = live
    partner = conn.search("res.partner", [], limit=1)[0]
    menu = await handler._handle_report_list_tool("sale.order", order)

    with pytest.raises(Exception, match="not in the Print menu"):
        await handler._handle_report_print_tool("res.partner", partner, menu.reports[0].report_id)
