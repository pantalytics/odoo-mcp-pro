"""/uploads/{token} with a bucket: the page, the shared drop zone, its signing calls."""

import re

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mcp_server_odoo.upload_s3 import S3UploadStore
from mcp_server_odoo.uploads import UploadStore, upload_route
from tests.helpers.fake_s3 import SETTINGS, FakeS3


@pytest.fixture
def setup():
    fake = FakeS3()
    store = S3UploadStore("https://mcp.example.com", SETTINGS, bucket=fake.bucket())
    client = TestClient(Starlette(routes=[upload_route(store)]))
    batch, page = store.ask_page("alice", "call")
    return fake, store, client, f"/uploads/{batch}"


def test_the_page_is_the_shared_drop_zone_and_may_reach_only_the_bucket(setup):
    _, _, client, base = setup
    page = client.get(base)
    assert page.status_code == 200
    assert "Send files to Odoo" in page.text and "\u2014" not in page.text
    assert f'src="{base}/assets/vendor/uppy/uppy.min.js"' in page.text
    assert f'src="{base}/assets/upload.js"' in page.text
    assert 'data-state="open"' in page.text and "{{" not in page.text
    csp = page.headers["content-security-policy"]
    assert f"connect-src 'self' {SETTINGS.origin};" in csp
    # nothing from another host: the font and logo are data: URLs in the page
    assert not re.search(r'(?:src|href|url)[=(]"?(?:https?:)?//', page.text)
    assert "font-src data:;" in csp and 'src="data:image/png;base64,' in page.text
    js = client.get(f"{base}/assets/vendor/uppy/uppy.min.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert b"Uppy" in js.content
    ours = client.get(f"{base}/assets/upload.js")
    assert ours.status_code == 200 and b"FileUpload" in ours.content
    assert client.get(f"{base}/assets/vendor/uppy/uppy.min.css").status_code == 200
    assert client.get(f"{base}/assets/upload.css").status_code == 200
    assert client.get(f"{base}/assets/vendor/uppy/LICENSE").status_code == 404
    assert client.get(f"{base}/assets/__init__.py").status_code == 404
    assert client.get(f"{base}/assets/../upload_s3.py").status_code == 404


def test_a_bad_token_shows_the_gone_page_and_signs_nothing(setup):
    _, _, client, _ = setup
    page = client.get("/uploads/" + "A" * 60)
    assert 'data-state="gone"' in page.text
    r = client.post("/uploads/" + "A" * 60 + "/s3/put", json={"name": "k", "size": 1})
    assert (r.status_code, r.json()) == (401, {"error": "malformed"})


def test_signing_a_put_and_sending_it_lands_in_the_batch(setup):
    fake, store, client, base = setup
    r = client.post(f"{base}/s3/put", json={"name": "a.pdf", "size": 3})
    assert r.status_code == 200, r.text
    signed = r.json()
    assert signed["key"].endswith("/a.pdf") and signed["url"].startswith(SETTINGS.origin)
    assert r.headers["cache-control"] == "no-store"
    assert signed["headers"] == {"x-amz-acl": "private"}  # what the page passes to Uppy
    assert fake.send("PUT", signed["url"], b"abc").status_code == 403
    assert fake.send("PUT", signed["url"], b"abc", signed["headers"]).status_code == 200
    assert list(fake.objects.values()) == [b"abc"]


def test_the_multipart_calls_are_signed_and_refusals_are_json(setup):
    fake, _, client, base = setup
    created = client.post(f"{base}/s3/create", json={"name": "a.zip", "size": 9 * 1024 * 1024})
    key = created.json()["key"]
    sealed = {"size": created.json()["size"], "sizeSig": created.json()["sizeSig"]}
    started = fake.send("POST", created.json()["url"], headers=created.json()["headers"])
    upload_id = started.text.split("<UploadId>")[1].split("<")[0]
    for action, extra in [
        ("part", {"partNumber": 2, **sealed}),
        ("list", {}),
        ("complete", {}),
        ("abort", {}),
    ]:
        r = client.post(f"{base}/s3/{action}", json={"key": key, "uploadId": upload_id, **extra})
        assert r.status_code == 200, (action, r.text)
        assert f"uploadId={upload_id}" in r.json()["url"]
    r = client.post(f"{base}/s3/part", json={"key": key, "uploadId": "u1", "partNumber": 0})
    assert (r.status_code, r.json()["error"]) == (400, "bad_request")
    big = client.post(f"{base}/s3/put", json={"name": "x.pdf", "size": 30 << 20})
    assert (big.status_code, big.json()["error"]) == (413, "too_large")
    assert client.post(f"{base}/s3/nope", json={}).status_code == 404
    assert client.post(f"{base}/s3/put", content=b"not json").status_code == 400
    assert client.post(f"{base}/s3/put", content=b"x" * 5000).status_code == 413


def test_no_bytes_through_this_process(setup):
    _, _, client, base = setup
    assert client.put(base, content=b"abc").status_code == 405


def test_the_in_memory_store_keeps_its_own_route():
    store = UploadStore("https://mcp.example.com")
    route = upload_route(store)
    assert route.path == "/uploads/{token}"


@pytest.mark.parametrize(
    "token",
    ['x"><script>alert(1)</script>', "x%22%3E%3Cscript%3Ealert(1)%3C/script%3E", "a'b", "a<b"],
)
def test_a_token_with_markup_never_reaches_the_page(setup, token):
    _, _, client, _ = setup
    page = client.get("/uploads/" + token)
    assert page.status_code == 404
    assert "<script>alert" not in page.text
