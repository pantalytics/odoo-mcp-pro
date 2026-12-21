"""file_batch_list, and file_upload / binary_field_set taking one file of a batch.

The whole road with the real MCP client and a signature-checking fake
bucket: file_upload without a file gives the page; the page signs and the
"browser" sends to the bucket; the AI lists the batch and puts each file
somewhere, one per call; a used file leaves the bucket.
"""

import base64
import io
import zipfile
from unittest.mock import Mock

import pytest
from mcp.client import Client

from mcp_server_odoo.access_control import AccessController
from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.object_storage import S3Client
from mcp_server_odoo.server import create_fastmcp_app
from mcp_server_odoo.tools import register_tools
from mcp_server_odoo.upload_s3 import S3UploadStore
from mcp_server_odoo.uploads import UploadStore
from tests.helpers.fake_s3 import SETTINGS, FakeS3

PDF = b"%PDF-1.7 " + b"p" * 300
JPG = b"\xff\xd8\xff" + b"j" * 200


def _setup(bucket=True):
    conn = Mock()
    conn.is_authenticated = True
    conn._base_url = "https://acme.odoo.com"
    conn.read.return_value = [{"id": 42, "display_name": "S00042"}]
    conn.create.return_value = 501
    conn.write.return_value = True
    conn.fields_get.side_effect = lambda model: (
        {"raw": {"type": "binary"}}
        if model == "ir.attachment"
        else {"image_1920": {"type": "image"}, "name": {"type": "char"}}
    )
    app = create_fastmcp_app(file_uploads=True)
    config = OdooConfig(url="https://acme.odoo.com", api_key="k", database="db")
    handler = register_tools(app, conn, Mock(spec=AccessController), config)
    fake = FakeS3()
    if bucket:
        handler.uploads = S3UploadStore(
            "https://mcp.example.com", SETTINGS, client=S3Client(SETTINGS, transport=fake.transport)
        )
    else:
        handler.uploads = UploadStore("https://mcp.example.com")
    return app, handler, conn, fake


def _drop(store, fake, batch, name, data):
    payload = store.page_payload(batch)
    store.seed(payload)
    signed = store.sign(payload, "put", {"key": f"r/{name}", "name": name, "size": len(data)})
    assert fake.send("PUT", signed["url"], data).status_code == 200


def _zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_a_batch_from_the_page_into_odoo_one_file_per_call():
    app, handler, conn, fake = _setup()
    async with Client(app) as client:
        asked = await client.call_tool("file_upload", {"model": "sale.order", "record_id": 42})
        link = asked.structured_content
        assert link["status"] == "upload_needed" and link["batch"] == link["upload_id"]
        assert "file_batch_list" in link["message"]
        batch = link["batch"]
        _drop(handler.uploads, fake, batch, "bon.pdf", PDF)
        _drop(handler.uploads, fake, batch, "photos.zip", _zip({"SKU-1.jpg": JPG}))

        listed = await client.call_tool("file_batch_list", {"batch": batch})
        assert not listed.is_error, listed.content
        names = {f["name"]: f for f in listed.structured_content["files"]}
        assert set(names) == {"bon.pdf", "photos.zip", "photos.zip/SKU-1.jpg"}
        assert listed.structured_content["remaining"] == 2

        done = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "batch_file": {"batch": batch, "name": "bon.pdf"},
            },
        )
        assert not done.is_error, done.content
        vals = conn.create.call_args.args[1]
        assert vals["raw"] == base64.b64encode(PDF).decode() and vals["name"] == "bon.pdf"
        assert vals["mimetype"] == "application/pdf"

        image = await client.call_tool(
            "binary_field_set",
            {
                "model": "product.template",
                "record_id": 7,
                "field_name": "image_1920",
                "batch_file": {"batch": batch, "name": "photos.zip/SKU-1.jpg"},
            },
        )
        assert not image.is_error, image.content
        assert conn.write.call_args.args[2] == {"image_1920": base64.b64encode(JPG).decode()}

        again = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "batch_file": {"batch": batch, "name": "bon.pdf"},
            },
        )
        assert again.is_error and "No file named" in again.content[0].text
        empty = await client.call_tool("file_batch_list", {"batch": batch})
        assert empty.structured_content["total"] == 0
    assert fake.objects == {}


@pytest.mark.asyncio
async def test_the_one_file_page_retry_still_works_with_a_bucket():
    app, handler, conn, fake = _setup()
    args = {"model": "sale.order", "record_id": 42, "via": "page"}
    async with Client(app) as client:
        link = (await client.call_tool("file_upload", args)).structured_content
        _drop(handler.uploads, fake, link["upload_id"], "bon.pdf", PDF)
        done = await client.call_tool("file_upload", {**args, "upload_id": link["upload_id"]})
    assert not done.is_error, done.content
    assert conn.create.call_args.args[1]["name"] == "bon.pdf"


@pytest.mark.asyncio
async def test_via_is_the_callers_choice_and_says_what_it_needs():
    app, _, _, _ = _setup(bucket=False)
    async with Client(app) as client:
        direct = await client.call_tool(
            "file_upload", {"model": "sale.order", "record_id": 42, "via": "direct"}
        )
        assert direct.is_error and 'via="page"' in direct.content[0].text
        page = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "via": "page",
                "file": {"id": "f", "mimeType": "application/pdf", "size": 3},
            },
        )
        assert page.is_error and "takes no `file`" in page.content[0].text
        # Without a bucket the page is the old one-file page.
        old = await client.call_tool(
            "file_upload", {"model": "sale.order", "record_id": 42, "via": "page"}
        )
        assert old.structured_content["status"] == "upload_needed"
        assert "batch" not in old.structured_content


@pytest.mark.asyncio
async def test_no_bucket_means_no_batches_said_plainly():
    app, _, _, _ = _setup(bucket=False)
    async with Client(app) as client:
        listed = await client.call_tool("file_batch_list", {"batch": "x" * 60})
        assert listed.is_error and "no upload bucket" in listed.content[0].text
        bad = await client.call_tool(
            "binary_field_set",
            {
                "model": "product.template",
                "record_id": 7,
                "field_name": "image_1920",
                "source": "https://example.com/a.jpg",
                "batch_file": {"batch": "b", "name": "n"},
            },
        )
        assert bad.is_error and "exactly one" in bad.content[0].text


@pytest.mark.asyncio
async def test_someone_elses_batch_is_refused():
    app, handler, _, fake = _setup()
    batch, _ = handler.uploads.ask_page("someone-else", "call")
    _drop(handler.uploads, fake, batch, "bon.pdf", PDF)
    async with Client(app) as client:
        listed = await client.call_tool("file_batch_list", {"batch": batch})
        assert listed.is_error and "someone else" in listed.content[0].text
        used = await client.call_tool(
            "file_upload",
            {
                "model": "sale.order",
                "record_id": 42,
                "batch_file": {"batch": batch, "name": "bon.pdf"},
            },
        )
        assert used.is_error
    assert len(fake.objects) == 1


def test_the_tool_schemas_offer_the_choice():
    import asyncio

    app, _, _, _ = _setup()
    tools = {t.name: t for t in asyncio.run(app.list_tools())}
    upload = tools["file_upload"].input_schema["properties"]
    assert "batch_file" in upload and "via" in upload
    assert "direct" in str(upload["via"]) and "page" in str(upload["via"])
    assert "batch_file" in tools["binary_field_set"].input_schema["properties"]
    assert "source" not in tools["binary_field_set"].input_schema.get("required", [])
