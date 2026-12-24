"""file_get(as_text=True): the words of a PDF or text file already in Odoo."""

import base64
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler, file_text


def pdf(text):
    """A one-page PDF with `text`, written by hand."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream),
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start


async def read(data, mimetype, index=""):
    meta = {"name": "bill", "mimetype": mimetype, "file_size": len(data), "type": "binary"}
    row = {"id": 4, "datas": base64.b64encode(data).decode(), "index_content": index, **meta}
    connection = Mock(is_authenticated=True, _base_url="http://odoo")
    connection.fields_get.return_value = {"datas": {}}
    connection.read.side_effect = lambda m, ids, fields=None: [row]
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, connection, Mock(), Mock(url="http://odoo"))
    return await handler._handle_file_get_tool(4, None, None, None, as_text=True)


@pytest.mark.asyncio
async def test_a_pdf():
    pytest.importorskip("pypdf")
    result = await read(pdf("Invoice F-2026-77 total 502.15"), "application/pdf")
    assert "F-2026-77 total 502.15" in result.structured_content["text"]
    assert "as written in the file" in result.content[0].text


@pytest.mark.asyncio
async def test_a_scan_says_it_has_no_text():
    pytest.importorskip("pypdf")
    result = await read(pdf(""), "application/pdf")
    assert result.structured_content["text"] == ""
    assert "holds no text" in result.content[0].text


@pytest.mark.asyncio
async def test_what_odoo_indexed_goes_first():
    result = await read(b"%PDF-broken", "application/pdf", index="Read by Odoo")
    assert result.structured_content["text"] == "Read by Odoo"


@pytest.mark.asyncio
async def test_a_text_file_and_a_photo():
    assert "é" in (await read("caf\u00e9".encode("cp1252"), "text/csv")).content[0].text
    with pytest.raises(ValidationError, match="image/png cannot be read as text"):
        await read(b"\x89PNG", "image/png", index="image")


def test_a_broken_pdf_and_no_reader_are_named(monkeypatch):
    with pytest.raises(ValidationError, match="No text: "):
        file_text.text_of(b"%PDF-1.4 nothing", "application/pdf")
    done = Mock(stdout=b'{"error": "no_reader"}')
    monkeypatch.setattr(file_text.subprocess, "run", Mock(return_value=done))
    with pytest.raises(ValidationError, match="'pdf' extra"):
        file_text.text_of(b"%PDF-1.4", "application/pdf")


def test_the_reader_gets_no_environment(monkeypatch):
    run = Mock(return_value=Mock(stdout=b'{"text": "x"}'))
    monkeypatch.setattr(file_text.subprocess, "run", run)
    assert file_text.text_of(b"%PDF-1.4", "application/pdf") == "x"
    assert run.call_args.kwargs["env"] == {}


def test_the_reader_hands_back_no_more_than_is_shown(monkeypatch):
    pytest.importorskip("pypdf")
    monkeypatch.setattr(file_text, "MAX_TEXT", 50)
    assert len(file_text.text_of(pdf("a" * 5000), "application/pdf")) == 51


def test_two_readers_at_a_time(monkeypatch):
    busy, most = [], []

    def reader(*args, **kwargs):
        busy.append(1)
        most.append(len(busy))
        time.sleep(0.02)
        busy.pop()
        return Mock(stdout=b'{"text": "x"}')

    monkeypatch.setattr(file_text.subprocess, "run", reader)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: file_text.text_of(b"%PDF-1.4", "application/pdf"), range(8)))
    assert max(most) == 2
