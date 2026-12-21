"""The bucket-backed upload store, against a signature-checking fake bucket.

ADR 0005: the server only signs; bytes go to the bucket on presigned URLs;
state lives in the token, so a second store (a restart) picks up where the
first left off; a zip is read by range; used files leave the bucket.
"""

import io
import zipfile

import pytest

from mcp_server_odoo.downloads import sha256_digest
from mcp_server_odoo.object_storage import S3Client
from mcp_server_odoo.upload_s3 import PART_BYTES, S3UploadStore, upload_store
from mcp_server_odoo.uploads import UploadRefused, UploadStore
from tests.helpers.fake_s3 import SETTINGS, FakeS3

PDF = b"%PDF-1.7 " + b"x" * 500
URL = "https://mcp.example.com"


def _store(fake=None, **kw):
    fake = fake or FakeS3()
    store = S3UploadStore(URL, SETTINGS, client=S3Client(SETTINGS, transport=fake.transport), **kw)
    return store, fake


def _file(data=PDF, fid="f1"):
    return {
        "id": fid,
        "mimeType": "application/pdf",
        "size": len(data),
        "digest": {"algorithm": "sha-256", "value": sha256_digest(data)},
    }


def test_the_factory_keeps_memory_without_a_bucket():
    assert isinstance(upload_store(URL), UploadStore)
    assert isinstance(upload_store(URL, SETTINGS), S3UploadStore)


@pytest.mark.asyncio
async def test_files_extension_target_is_a_presigned_put_bound_to_its_size():
    store, fake = _store()
    state, targets = store.ask("alice", "call", [_file()])
    target = targets[0]
    assert target["url"].startswith(SETTINGS.origin + "/uploads/")
    assert "content-length" in target["url"].lower()
    assert target["headers"] == {"Content-Type": "application/pdf"}
    assert fake.send("PUT", target["url"], PDF[:-1]).status_code == 403  # wrong size
    with pytest.raises(UploadRefused, match="not arrived"):
        await store.take(state, "alice", "call")
    assert fake.send("PUT", target["url"], PDF).status_code == 200
    with pytest.raises(UploadRefused, match="another call"):
        await store.take(state, "alice", "other call")
    with pytest.raises(UploadRefused, match="someone else"):
        await store.take(state, "bob", "call")
    # A restart: a new store, the same settings, the same token.
    again, _ = _store(fake)
    assert await again.take(state, "alice", "call") == {"f1": PDF}
    assert fake.objects == {}
    with pytest.raises(UploadRefused):
        await again.take(state, "alice", "call")


@pytest.mark.asyncio
async def test_a_file_that_does_not_match_its_digest_ends_the_state():
    store, fake = _store()
    state, targets = store.ask("alice", "c", [_file()])
    other = PDF.replace(b"x", b"y")
    fake.send("PUT", targets[0]["url"], other)
    with pytest.raises(UploadRefused, match="digest"):
        await store.take(state, "alice", "c")
    assert fake.objects == {}


def test_asks_count_against_the_caps():
    store, _ = _store(max_signed_per_owner=1000)
    store.ask("alice", "c1", [_file(b"a" * 600)])
    with pytest.raises(UploadRefused, match="too many uploads"):
        store.ask("alice", "c2", [_file(b"a" * 600)])
    store.ask("bob", "c3", [_file(b"a" * 600)])


def _drop(store, fake, batch, name, data, ref=None):
    """What the upload page does for one file: sign, then send to the bucket."""
    payload = store.page_payload(batch)
    store.seed(payload)
    body = {"key": ref or f"run-1/{name}", "name": name, "size": len(data)}
    if len(data) <= PART_BYTES:
        signed = store.sign(payload, "put", body)
        assert fake.send("PUT", signed["url"], data).status_code == 200
        return signed["key"]
    created = store.sign(payload, "create", body)
    response = fake.send("POST", created["url"])
    upload_id = response.text.split("<UploadId>")[1].split("<")[0]
    key = created["key"]
    parts = []
    for n, start in enumerate(range(0, len(data), PART_BYTES), start=1):
        signed = store.sign(payload, "part", {"key": key, "uploadId": upload_id, "partNumber": n})
        assert fake.send("PUT", signed["url"], data[start : start + PART_BYTES]).status_code == 200
        parts.append(n)
    done = store.sign(payload, "complete", {"key": key, "uploadId": upload_id})
    xml = "".join(f"<Part><PartNumber>{n}</PartNumber><ETag>e</ETag></Part>" for n in parts)
    body = f"<CompleteMultipartUpload>{xml}</CompleteMultipartUpload>".encode()
    assert fake.send("POST", done["url"], body).status_code == 200
    return key


def _zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
        z.writestr("__MACOSX/._a.jpg", b"junk")
        z.writestr("photos/", b"")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_a_page_with_one_file_answers_the_old_retry():
    store, fake = _store()
    batch, page = store.ask_page("alice", "call")
    assert page == f"{URL}/uploads/{batch}"
    with pytest.raises(UploadRefused, match="Nothing has arrived"):
        await store.take_received(batch, "alice", "call")
    _drop(store, fake, batch, "Bon 12.pdf", PDF)
    got = (await store.take_received(batch, "alice", "call"))["page"]
    assert (got.data, got.name, got.mime_type) == (PDF, "Bon 12.pdf", "application/pdf")
    assert fake.objects == {}


@pytest.mark.asyncio
async def test_a_batch_of_many_files_and_a_zip_is_listed_and_used_one_by_one():
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    photos = {f"photos/SKU-{i}.jpg": bytes([i]) * (1000 + i) for i in range(3)}
    archive = _zip(photos)
    _drop(store, fake, batch, "a.pdf", PDF)
    _drop(store, fake, batch, "a.pdf", PDF + b"2", ref="run-1/other/a.pdf")
    _drop(store, fake, batch, "images.zip", archive)
    with pytest.raises(UploadRefused, match="file_batch_list"):
        await store.take_received(batch, "alice", "call")
    with pytest.raises(UploadRefused, match="someone else"):
        await store.batch_files(batch, "bob")
    files = {f.name: f for f in await store.batch_files(batch, "alice")}
    twins = sorted(n for n in files if n.startswith("a ("))
    assert len(twins) == 2 and "a.pdf" not in files
    assert set(files) == set(twins) | {"images.zip"} | {f"images.zip/{n}" for n in photos}
    assert files["images.zip"].members == 3
    member = files["images.zip/photos/SKU-1.jpg"]
    assert (member.size, member.mime_type, member.zip) == (1001, "image/jpeg", "images.zip")
    # A member is read by range: never a GET of the whole archive.
    fake.requests.clear()
    file, data = await store.batch_read(batch, "alice", "images.zip/photos/SKU-1.jpg")
    assert data == photos["photos/SKU-1.jpg"]
    await store.batch_consume(batch, "alice", file)
    reads = [r for r in fake.requests if r[0] == "GET" and r[1].endswith("images.zip")]
    assert reads and all(r[3] for r in reads)
    files = {f.name: f for f in await store.batch_files(batch, "alice")}
    assert files["images.zip/photos/SKU-1.jpg"].used
    with pytest.raises(UploadRefused, match="already"):
        await store.batch_read(batch, "alice", "images.zip/photos/SKU-1.jpg")
    for name in ("images.zip/photos/SKU-0.jpg", "images.zip/photos/SKU-2.jpg", twins[0]):
        file, _ = await store.batch_read(batch, "alice", name)
        await store.batch_consume(batch, "alice", file)
    left = await store.batch_files(batch, "alice")
    assert [f.name for f in left] == ["a.pdf"] and left[0].alias == twins[1]
    _, data = await store.batch_read(batch, "alice", twins[1])  # its name still works
    assert data in (PDF, PDF + b"2")
    assert len(fake.objects) == 1  # the zip and its markers are gone too
    with pytest.raises(UploadRefused, match="No file named"):
        await store.batch_read(batch, "alice", "missing.pdf")


@pytest.mark.asyncio
async def test_a_large_zip_goes_up_in_parts_and_is_read_by_range():
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    import os

    big = {"big.bin": os.urandom(PART_BYTES + 1000), "small.txt": b"hello"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for name, data in big.items():
            z.writestr(name, data)
    _drop(store, fake, batch, "set.zip", buf.getvalue())
    assert sum(1 for r in fake.requests if r[2]) == 2  # two parts
    fake.requests.clear()
    _, data = await store.batch_read(batch, "alice", "set.zip/small.txt")
    assert data == b"hello"
    reads = [r for r in fake.requests if r[0] == "GET" and r[1].endswith("set.zip")]
    assert 1 <= len(reads) <= 4 and all(r[3] for r in reads)


def test_the_page_signs_only_inside_its_own_batch():
    store, _ = _store()
    batch, _ = store.ask_page("alice", "call")
    other, _ = store.ask_page("bob", "call")
    payload = store.page_payload(batch)
    key = store.sign(payload, "put", {"key": "r/a.pdf", "name": "a.pdf", "size": 10})["key"]
    foreign = store.sign(store.page_payload(other), "put", {"key": "r/b", "name": "b", "size": 1})
    with pytest.raises(UploadRefused, match="not part of this upload"):
        store.sign(payload, "part", {"key": foreign["key"], "uploadId": "u", "partNumber": 1})
    with pytest.raises(UploadRefused, match="not part"):
        store.sign(payload, "complete", {"key": "uploads/x/y/z.1/a", "uploadId": "u"})
    with pytest.raises(UploadRefused, match="part number"):
        store.sign(payload, "part", {"key": key, "uploadId": "u", "partNumber": 2})
    with pytest.raises(UploadRefused, match="Unknown"):
        store.sign(payload, "rename", {"key": key, "uploadId": "u"})
    with pytest.raises(UploadRefused, match="size"):
        store.sign(payload, "put", {"key": "r/c", "name": "c"})


def test_part_urls_carry_each_parts_own_length():
    store, _ = _store()
    batch, _ = store.ask_page("alice", "call")
    payload = store.page_payload(batch)
    size = 2 * PART_BYTES + 7
    key = store.sign(payload, "create", {"key": "r/x.zip", "name": "x.zip", "size": size})["key"]
    from urllib.parse import parse_qs, urlsplit

    def length(n):
        url = store.sign(payload, "part", {"key": key, "uploadId": "u", "partNumber": n})["url"]
        return parse_qs(urlsplit(url).query)["X-Amz-SignedHeaders"][0]

    assert length(1) == length(3) == "content-length;host"
    with pytest.raises(UploadRefused):
        store.sign(payload, "part", {"key": key, "uploadId": "u", "partNumber": 4})


def test_sizes_are_capped_per_file_and_per_batch():
    store, _ = _store(max_batch_bytes=60 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    payload = store.page_payload(batch)
    with pytest.raises(UploadRefused, match="only a zip"):
        store.sign(payload, "put", {"key": "r/a.pdf", "name": "a.pdf", "size": 26 * 1024 * 1024})
    store.sign(payload, "create", {"key": "r/a.zip", "name": "a.zip", "size": 40 * 1024 * 1024})
    with pytest.raises(UploadRefused, match="over its"):
        store.sign(payload, "create", {"key": "r/b.zip", "name": "b.zip", "size": 30 * 1024 * 1024})
    with pytest.raises(UploadRefused, match="over 60 MB"):
        store.sign(payload, "create", {"key": "r/c.zip", "name": "c.zip", "size": 61 * 1024 * 1024})


def test_an_expired_batch_signs_nothing():
    now = [1000.0]
    store, _ = _store(clock=lambda: now[0], ttl_seconds=60)
    batch, _ = store.ask_page("alice", "call")
    now[0] += 61
    with pytest.raises(UploadRefused, match="expired"):
        store.page_payload(batch)


def test_a_restart_counts_the_batch_again_from_the_bucket():
    store, fake = _store(max_batch_bytes=30 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    _drop(store, fake, batch, "a.zip", b"z" * (20 * 1024 * 1024))
    again, _ = _store(fake, max_batch_bytes=30 * 1024 * 1024)
    payload = again.page_payload(batch)
    again.seed(payload)
    with pytest.raises(UploadRefused, match="over its"):
        again.sign(payload, "create", {"key": "r/b.zip", "name": "b.zip", "size": 20 * 1024 * 1024})


@pytest.mark.asyncio
async def test_listing_pages_through_a_long_batch():
    store, fake = _store(FakeS3(page_size=2))
    batch, _ = store.ask_page("alice", "call")
    for i in range(5):
        _drop(store, fake, batch, f"f{i}.txt", b"t" * (i + 1))
    assert len(await store.batch_files(batch, "alice")) == 5
