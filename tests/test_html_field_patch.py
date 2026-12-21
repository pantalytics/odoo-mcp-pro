"""html_field_patch: append, replace a passage, replace a section (#257)."""

from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.html_patch import HtmlPatchResult
from mcp_server_odoo.tools.html_sections import headings, replace_section, replace_text

ARTICLE = (
    "<h1>Handbook</h1><p>Intro</p>"
    "<h2>Pricing</h2><p>Old price</p><div><h3>Discounts</h3><p>None</p></div>"
    "<h2>Support</h2><p>Mail us</p>"
)
FIELDS = {
    "name": {"type": "char"},
    "body": {"type": "html"},
    "write_date": {"type": "datetime"},
}


def _conn(body=ARTICLE, stamps=("2026-12-01 10:00:00", "2026-12-01 10:00:00")):
    conn = Mock()
    conn.is_authenticated = True
    conn._base_url = "http://odoo"
    conn.fields_get.return_value = FIELDS
    first = [{"id": 4, "body": body, "write_date": stamps[0]}]
    conn.read.side_effect = [first, [{"id": 4, "write_date": stamps[1]}]]
    conn.write.return_value = True
    return conn


def _handler(conn):
    app = Mock()
    app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
    return OdooToolHandler(app, conn, Mock(), Mock(url="http://odoo"))


def _written(conn):
    return conn.write.call_args.args[2]["body"]


@pytest.mark.asyncio
async def test_append_adds_at_the_end():
    conn = _conn()
    result = await _handler(conn)._handle_html_patch_tool(
        "knowledge.article", 4, "body", "append", "<p>New</p>"
    )
    assert _written(conn) == ARTICLE + "<p>New</p>"
    assert result["length_after"] == len(ARTICLE) + 10
    assert "Added 10 characters" in result["message"]
    HtmlPatchResult(**result)


@pytest.mark.asyncio
async def test_replace_section_keeps_the_heading_and_the_rest():
    conn = _conn()
    await _handler(conn)._handle_html_patch_tool(
        "knowledge.article", 4, "body", "replace_section", "<p>New price</p>", heading=" pricing "
    )
    assert _written(conn) == (
        "<h1>Handbook</h1><p>Intro</p><h2>Pricing</h2><p>New price</p><h2>Support</h2><p>Mail us</p>"
    )


@pytest.mark.asyncio
async def test_replace_text_once():
    conn = _conn()
    await _handler(conn)._handle_html_patch_tool(
        "knowledge.article", 4, "body", "replace_text", "Mail or call us", find="Mail us"
    )
    assert _written(conn) == ARTICLE.replace("Mail us", "Mail or call us")


@pytest.mark.asyncio
async def test_a_passage_found_twice_is_refused_with_the_count():
    conn = _conn(body="<p>a</p><p>a</p>")
    with pytest.raises(ValidationError, match="occurs 2 times"):
        await _handler(conn)._handle_html_patch_tool(
            "knowledge.article", 4, "body", "replace_text", "b", find="<p>a</p>"
        )
    conn.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_field_that_is_not_html_is_refused():
    conn = _conn()
    with pytest.raises(ValidationError, match="not html"):
        await _handler(conn)._handle_html_patch_tool("knowledge.article", 4, "name", "append", "x")
    conn.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_record_written_meanwhile_is_not_overwritten():
    conn = _conn(stamps=("2026-12-01 10:00:00", "2026-12-01 10:00:05"))
    with pytest.raises(ValidationError, match="changed while patching"):
        await _handler(conn)._handle_html_patch_tool(
            "knowledge.article", 4, "body", "append", "<p>x</p>"
        )
    conn.write.assert_not_called()


@pytest.mark.asyncio
async def test_an_empty_field_takes_an_append():
    conn = _conn(body=False)
    await _handler(conn)._handle_html_patch_tool("project.task", 4, "body", "append", "<p>x</p>")
    assert _written(conn) == "<p>x</p>"


def test_no_heading_or_several_are_refused_and_listed():
    with pytest.raises(ValidationError, match="No heading has.*h2 'Pricing'"):
        replace_section(ARTICLE, "Prices", "x")
    with pytest.raises(ValidationError, match="2 headings have"):
        replace_section("<h2>A</h2><p>1</p><h2>A</h2><p>2</p>", "A", "x")


def test_a_section_ends_where_its_element_ends():
    html = "<div><h2>A</h2><p>a</p></div><div><h2>B</h2><p>b</p></div>"
    new, old_len, new_len = replace_section(html, "A", "<p>z</p>")
    assert new == "<div><h2>A</h2><p>z</p></div><div><h2>B</h2><p>b</p></div>"
    assert (old_len, new_len) == (8, 8)


def test_a_last_section_runs_to_the_end_and_a_lower_heading_belongs_to_it():
    new, _, _ = replace_section(ARTICLE, "Handbook", "<p>All</p>")
    assert new == "<h1>Handbook</h1><p>All</p>"
    new, _, _ = replace_section(ARTICLE, "Discounts", "<p>10%</p>")
    assert "<h3>Discounts</h3><p>10%</p></div><h2>Support</h2>" in new


def test_headings_with_markup_and_line_breaks_match_on_their_text():
    html = "<h2>Opening\n <b>hours</b></h2>\n<p>9-5</p>\n<h2>Next</h2>"
    assert headings(html) == [(2, "Opening hours"), (2, "Next")]
    new, _, _ = replace_section(html, "opening hours", "<p>8-6</p>")
    assert new == "<h2>Opening\n <b>hours</b></h2><p>8-6</p><h2>Next</h2>"


def test_replace_text_deletes_with_an_empty_replacement():
    assert replace_text("<p>a</p><p>b</p>", "<p>b</p>", "") == "<p>a</p>"
    with pytest.raises(ValidationError, match="does not occur"):
        replace_text("<p>a</p>", "zzz", "")


def test_heading_text_breaks_at_br_and_ignores_zero_width():
    html = "<h2>Plan<br>2027</h2><p>a</p><h2>\ufeffA</h2><p>b</p>"
    assert headings(html) == [(2, "Plan 2027"), (2, "A")]
    new, _, _ = replace_section(html, "plan 2027", "<p>z</p>")
    assert new.startswith("<h2>Plan<br>2027</h2><p>z</p><h2>")
    new, _, _ = replace_section(html, "A", "<p>y</p>")
    assert new.endswith("<h2>\ufeffA</h2><p>y</p>")


@pytest.mark.asyncio
async def test_another_writer_right_after_us_is_reported():
    conn = _conn()
    conn.uid = 2
    conn.fields_get.return_value = {**FIELDS, "write_uid": {"type": "many2one"}}
    conn.read.side_effect = [
        [{"id": 4, "body": ARTICLE, "write_date": "t"}],
        [{"id": 4, "write_date": "t"}],
        [{"id": 4, "write_uid": [7, "Someone"]}],
    ]
    result = await _handler(conn)._handle_html_patch_tool(
        "knowledge.article", 4, "body", "append", "<p>x</p>"
    )
    assert "may have been overwritten" in result["message"]
    conn.write.assert_called_once()
