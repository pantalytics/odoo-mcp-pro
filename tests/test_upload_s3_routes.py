"""/uploads/{token} with a bucket: the Uppy page, its assets, its signing calls."""

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mcp_server_odoo.object_storage import S3Client
from mcp_server_odoo.upload_s3 import S3UploadStore
from mcp_server_odoo.uploads import UploadStore, upload_route
from tests.helpers.fake_s3 import SETTINGS, FakeS3


@pytest.fixture
def setup():
    fake = FakeS3()
    store = S3UploadStore(
        "https://mcp.example.com", SETTINGS, client=S3Client(SETTINGS, transport=fake.transport)
    )
    client = TestClient(Starlette(routes=[upload_route(store)]))
    batch, page = store.ask_page("alice", "call")
    return fake, store, client, f"/uploads/{batch}"


def test_the_page_is_uppy_from_this_package_and_may_reach_only_the_bucket(setup):
    _, _, client, base = setup
    page = client.get(base)
    assert page.status_code == 200
    assert "Send files to Odoo" in page.text and "\u2014" not in page.text
    assert f'src="{base}/assets/uppy.min.js"' in page.text
    assert 'data-state="open"' in page.text and "{{" not in page.text
    csp = page.headers["content-security-policy"]
    assert f"connect-src 'self' {SETTINGS.origin};" in csp
    assert "cdn" not in page.text.lower()
    js = client.get(f"{base}/assets/uppy.min.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert b"globalThis" in js.content or b"Uppy" in js.content
    assert client.get(f"{base}/assets/uppy.min.css").status_code == 200
    assert client.get(f"{base}/assets/LICENSE").status_code == 404
    assert client.get(f"{base}/assets/../upload_s3.py").status_code == 404


def test_a_bad_token_shows_the_gone_page_and_signs_nothing(setup):
    _, _, client, _ = setup
    page = client.get("/uploads/" + "A" * 60)
    assert 'data-state="gone"' in page.text
    r = client.post("/uploads/" + "A" * 60 + "/s3/put", json={"key": "k", "size": 1})
    assert r.status_code == 404 and "expired" in r.json()["error"]


def test_signing_a_put_and_sending_it_lands_in_the_batch(setup):
    fake, store, client, base = setup
    r = client.post(f"{base}/s3/put", json={"key": "run/a.pdf", "name": "a.pdf", "size": 3})
    assert r.status_code == 200, r.text
    signed = r.json()
    assert signed["key"].endswith("/a.pdf") and signed["url"].startswith(SETTINGS.origin)
    assert r.headers["cache-control"] == "no-store"
    assert fake.send("PUT", signed["url"], b"abc").status_code == 200
    assert list(fake.objects.values()) == [b"abc"]


def test_the_multipart_calls_are_signed_and_refusals_are_json(setup):
    _, _, client, base = setup
    created = client.post(
        f"{base}/s3/create", json={"key": "r/a.zip", "name": "a.zip", "size": 9 * 1024 * 1024}
    ).json()
    key = created["key"]
    for action, extra in [
        ("part", {"partNumber": 2}),
        ("complete", {}),
        ("parts", {}),
        ("abort", {}),
    ]:
        r = client.post(f"{base}/s3/{action}", json={"key": key, "uploadId": "u1", **extra})
        assert r.status_code == 200, (action, r.text)
        assert "uploadId=u1" in r.json()["url"]
    r = client.post(f"{base}/s3/part", json={"key": key, "uploadId": "u1", "partNumber": 3})
    assert r.status_code == 400 and "part number" in r.json()["error"]
    big = client.post(f"{base}/s3/put", json={"key": "r/x.pdf", "name": "x.pdf", "size": 30 << 20})
    assert big.status_code == 413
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
