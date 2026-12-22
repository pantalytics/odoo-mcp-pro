"""What the live test of 2026-12-22 found in the upload roads, each pinned.

1. A program named .pdf went into Odoo as application/pdf: the bytes are
   checked now, programs refused, an Image field takes only an image, and a
   known type in the bytes beats the declared one.
2. A zip member's "../" reached the AI: names are listed cleaned and flagged.
3. Second use of an upload, or of a batch file, says it was used; sizes read
   as MB, not bytes.
4. The direct link no longer claims it takes one upload: a presigned PUT
   can be repeated.
"""

import base64

import pytest
from mcp.client import Client

from mcp_server_odoo.downloads import FILES_EXTENSION
from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.sizes import size_words
from mcp_server_odoo.tools import binary
from mcp_server_odoo.tools.file_content import checked_mime_type
from mcp_server_odoo.tools.upload import _check_file, upload_link
from mcp_server_odoo.upload_batch_files import clean_member_path
from mcp_server_odoo.uploads import UploadRefused
from tests.test_file_batch_tools import _drop as drop_on_page
from tests.test_file_batch_tools import _setup, _zip
from tests.test_file_upload import _connection, _ctx, _handler
from tests.test_upload_s3_store import PDF as S3_PDF
from tests.test_upload_s3_store import _file, _store

EXE = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 120
PNG = b"\x89PNG\r\n\x1a\n" + b"i" * 64
PDF = b"%PDF-1.7\n" + b"d" * 64


@pytest.mark.parametrize(
    "head",
    [b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"#!"],
)
def test_a_program_is_refused_whatever_it_is_called(head):
    with pytest.raises(ValidationError, match="^executable_refused: This file is a program"):
        checked_mime_type(head + b"\x00" * 32, "application/pdf")


def test_the_bytes_decide_the_type_when_they_are_a_known_one():
    assert checked_mime_type(PNG, "application/pdf") == "image/png"
    assert checked_mime_type(PDF, "text/html") == "application/pdf"
    assert checked_mime_type(PDF, "application/pdf") == "application/pdf"
    # A .docx is a zip inside: it stays a .docx.
    docx = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert checked_mime_type(b"PK\x03\x04rest", docx) == docx
    # Bytes we do not know: the declared type stays.
    assert checked_mime_type(b"a,b\n1,2\n", "text/csv") == "text/csv"


def test_an_image_field_takes_only_an_image():
    assert checked_mime_type(PNG, None, image_field=True) == "image/png"
    with pytest.raises(ValidationError, match="^not_an_image: This field takes an image"):
        checked_mime_type(PDF, "image/png", image_field=True)


async def _direct(handler, file, data, field_name=None):
    """The files-extension road: ask, PUT into the store, call again."""
    asked = await handler._handle_file_upload_tool("sale.order", 42, file, field_name, ctx=_ctx())
    token = asked.meta[FILES_EXTENSION]["uploads"][0]["url"].rsplit("/", 1)[-1]
    assert handler.uploads.receive(token, data) is None
    return await handler._handle_file_upload_tool(
        "sale.order", 42, file, field_name, ctx=_ctx(asked.request_state)
    )


def _described(data, name="factuur.pdf", mime="application/pdf"):
    return {"id": "f1", "name": name, "mimeType": mime, "size": len(data)}


@pytest.mark.asyncio
async def test_file_upload_refuses_a_program_named_pdf_and_writes_nothing():
    conn = _connection()
    handler = _handler(conn)
    with pytest.raises(ValidationError, match="executable_refused"):
        await _direct(handler, _described(EXE), EXE)
    conn.create.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_stores_the_type_the_bytes_have():
    conn = _connection()
    handler = _handler(conn)
    await _direct(handler, _described(PNG), PNG)
    assert conn.create.call_args.args[1]["mimetype"] == "image/png"


@pytest.mark.asyncio
async def test_file_upload_into_an_image_field_takes_only_an_image():
    conn = _connection(fields={"image_1920": {"type": "image"}})
    handler = _handler(conn)
    with pytest.raises(ValidationError, match="not_an_image"):
        await _direct(handler, _described(PDF), PDF, field_name="image_1920")
    conn.write.assert_not_called()


@pytest.mark.asyncio
async def test_binary_field_set_refuses_a_program_from_a_url(monkeypatch):
    async def fetch(source, *, max_bytes):
        return EXE

    monkeypatch.setattr(binary, "fetch_bytes", fetch)
    conn = _connection(fields={"x_doc": {"type": "binary"}})
    handler = _handler(conn)
    with pytest.raises(ValidationError, match="executable_refused"):
        await handler._handle_set_binary_field_tool(
            "sale.order", 42, "x_doc", "https://example.com/a.pdf"
        )
    conn.write.assert_not_called()


def test_a_member_path_never_climbs_out():
    assert clean_member_path("../evil.txt") == "evil.txt"
    assert clean_member_path("/etc/passwd") == "etc/passwd"
    assert clean_member_path("a\\..\\..\\b.txt") == "a/b.txt"
    assert clean_member_path("C:\\x.txt") == "x.txt"
    assert clean_member_path("../") == "file"
    assert clean_member_path("photos/SKU-1.jpg") == "photos/SKU-1.jpg"


@pytest.mark.asyncio
async def test_a_zip_with_climbing_names_is_listed_clean_and_usable_by_that_name():
    app, handler, conn, fake = _setup()
    members = {
        "../evil.txt": b"one",
        "/abs.txt": b"two",
        "dir\\back.txt": b"three",
        "evil.txt": b"four",
        "inner.zip": _zip({"x.txt": b"x"}),
    }
    async with Client(app) as client:
        asked = await client.call_tool("file_upload", {"model": "sale.order", "record_id": 42})
        batch = asked.structured_content["batch"]
        drop_on_page(handler.uploads, fake, batch, "z.zip", _zip(members))
        listed = await client.call_tool("file_batch_list", {"batch": batch})
        files = {f["name"]: f for f in listed.structured_content["files"]}
        assert not any(".." in name or "\\" in name for name in files)
        assert files["z.zip/evil.txt"]["unsafe_name"] is True
        assert files["z.zip/abs.txt"]["unsafe_name"] is True
        assert files["z.zip/dir/back.txt"]["unsafe_name"] is True
        assert "unsafe_name" not in files["z.zip/inner.zip"]
        assert files["z.zip/inner.zip"]["zip_inside"] is True
        # The real "evil.txt" kept a name of its own next to the cleaned one.
        twin = next(n for n in files if n.startswith("z.zip/evil (") and n.endswith(").txt"))
        assert "unsafe_name" not in files[twin]

        done = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "batch_file": {"batch": batch, "name": "z.zip/evil.txt"},
            },
        )
        assert not done.is_error, done.content
    vals = conn.create.call_args.args[1]
    assert vals["name"] == "evil.txt" and base64.b64decode(vals["raw"]) == b"one"


@pytest.mark.asyncio
async def test_a_program_in_a_batch_is_refused_and_stays_out_of_odoo():
    app, handler, conn, fake = _setup()
    async with Client(app) as client:
        asked = await client.call_tool("file_upload", {"model": "sale.order", "record_id": 42})
        batch = asked.structured_content["batch"]
        drop_on_page(handler.uploads, fake, batch, "factuur.pdf", EXE)
        refused = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "batch_file": {"batch": batch, "name": "factuur.pdf"},
            },
        )
    assert refused.is_error and "executable_refused" in refused.content[0].text
    conn.create.assert_not_called()


@pytest.mark.asyncio
async def test_a_second_use_of_a_bucket_upload_says_it_was_used():
    store, fake = _store()
    state, targets = store.ask("alice", "call", [_file()])
    with pytest.raises(UploadRefused) as waiting:
        await store.take(state, "alice", "call")
    assert waiting.value.reason == "not_arrived" and "state" not in str(waiting.value)
    assert "wait for it to finish" in str(waiting.value)
    assert fake.send("PUT", targets[0]["url"], S3_PDF, targets[0]["headers"]).status_code == 200
    await store.take(state, "alice", "call")
    with pytest.raises(UploadRefused) as again:
        await store.take(state, "alice", "call")
    assert again.value.reason == "already_used"
    assert str(again.value) == "already_used: This upload was already used. Ask for a new link."


@pytest.mark.asyncio
async def test_a_second_use_of_a_one_file_page_says_it_was_used():
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    drop_on_page(store, fake, batch, "bon.pdf", PDF)
    await store.take_received(batch, "alice", "call")
    with pytest.raises(UploadRefused, match="^already_used: This upload was already used"):
        await store.take_received(batch, "alice", "call")


def test_sizes_are_said_in_megabytes():
    assert size_words(26214400) == "25 MB"
    assert size_words(10 * 1024**3) == "10 GB"
    assert size_words(1536) == "1.5 KB"
    assert size_words(12) == "12 bytes"
    with pytest.raises(ValidationError) as e:
        _check_file({"id": "f", "mimeType": "application/pdf", "size": 30 * 1024 * 1024})
    assert str(e.value) == "The file is 30 MB; the most this tool takes is 25 MB"
    assert e.value.details == {"size_bytes": 30 * 1024 * 1024, "max_bytes": 26214400}


def test_the_direct_link_says_what_is_true():
    target = {"url": "https://b.example/k", "headers": {"Content-Type": "application/pdf"}}
    text = upload_link("st", target, {"size": 10}).content[0].text
    assert "takes one upload" not in text
    assert "works for an hour. Upload it once." in text


def test_nothing_new_has_an_em_dash():
    from mcp_server_odoo import uploads
    from mcp_server_odoo.tools import file_content

    assert "\u2014" not in uploads.ALREADY_USED + uploads.NOT_ARRIVED
    assert "\u2014" not in open(file_content.__file__, encoding="utf-8").read()
