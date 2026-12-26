"""The bucket-backed upload store, against a signature-checking fake bucket.

ADR 0005: the server only signs; bytes go to the bucket on presigned URLs;
state lives in the token, so a second store (a restart) picks up where the
first left off; a zip is read by range; used files leave the bucket. The
bucket client, tokens, signer and zip reader are odoo-open-file-upload's;
what is tested here is how this package puts them together, and its caps.
"""

import io
import shlex
import zipfile
from urllib.parse import parse_qs, urlsplit

import pytest

from mcp_server_odoo.downloads import sha256_digest
from mcp_server_odoo.tools.upload import upload_link
from mcp_server_odoo.upload_s3 import PART_BYTES, S3UploadStore, upload_store
from mcp_server_odoo.uploads import UploadRefused, UploadStore
from tests.helpers.fake_s3 import SETTINGS, FakeS3

PDF = b"%PDF-1.7 " + b"x" * 500
URL = "https://mcp.example.com"


def _only_markers(fake):
    """Every file is gone; what stays is the empty used markers (a day, then the rule)."""
    return all("/_used/" in k and v == b"" for k, v in fake.objects.items())


def _store(fake=None, **kw):
    fake = fake or FakeS3()
    store = S3UploadStore(URL, SETTINGS, bucket=fake.bucket(), **kw)
    return store, fake


def _signed_headers(url):
    """The headers a presigned URL signs, lower case."""
    return parse_qs(urlsplit(url).query)["X-Amz-SignedHeaders"][0].split(";")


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
    # The client sends these headers; x-amz-acl is signed, Content-Type is not.
    assert target["headers"] == {"Content-Type": "application/pdf", "x-amz-acl": "private"}
    assert "x-amz-acl" in _signed_headers(target["url"])
    assert "content-type" not in _signed_headers(target["url"])
    headers = target["headers"]
    assert fake.send("PUT", target["url"], PDF[:-1], headers).status_code == 403  # wrong size
    assert fake.send("PUT", target["url"], PDF).status_code == 403  # no x-amz-acl
    public = {**headers, "x-amz-acl": "public-read"}
    assert fake.send("PUT", target["url"], PDF, public).status_code == 403
    with pytest.raises(UploadRefused, match="not arrived"):
        await store.take(state, "alice", "call")
    assert fake.send("PUT", target["url"], PDF, headers).status_code == 200
    with pytest.raises(UploadRefused, match="another call"):
        await store.take(state, "alice", "other call")
    with pytest.raises(UploadRefused, match="someone else"):
        await store.take(state, "bob", "call")
    # A restart: a new store, the same settings, the same token.
    again, _ = _store(fake)
    assert await again.take(state, "alice", "call") == {"f1": PDF}
    assert _only_markers(fake)
    with pytest.raises(UploadRefused):
        await again.take(state, "alice", "call")


@pytest.mark.asyncio
async def test_a_file_that_does_not_match_its_digest_ends_the_state():
    store, fake = _store()
    state, targets = store.ask("alice", "c", [_file()])
    other = PDF.replace(b"x", b"y")
    fake.send("PUT", targets[0]["url"], other, targets[0]["headers"])
    with pytest.raises(UploadRefused, match="digest"):
        await store.take(state, "alice", "c")
    assert _only_markers(fake)


def test_asks_count_against_the_caps():
    store, _ = _store(max_signed_per_owner=1000)
    store.ask("alice", "c1", [_file(b"a" * 600)])
    with pytest.raises(UploadRefused, match="too many uploads"):
        store.ask("alice", "c2", [_file(b"a" * 600)])
    store.ask("bob", "c3", [_file(b"a" * 600)])


def sign(store, batch, operation, body):
    """One signing call of the upload page; the answer, or raise with the refusal."""
    status, answer = store.signer.handle(operation, batch, body)
    if status != 200:
        raise Refused(status, answer)
    return answer


class Refused(Exception):
    def __init__(self, status, answer):
        super().__init__(f"{status} {answer}")
        self.status, self.reason, self.detail = status, answer["error"], answer.get("detail", "")


def _drop(store, fake, batch, name, data):
    """What the upload page does for one file: sign, then send to the bucket."""
    body = {"name": name, "type": "application/octet-stream", "size": len(data)}
    if len(data) <= PART_BYTES:
        signed = sign(store, batch, "put", body)
        assert fake.send("PUT", signed["url"], data, signed["headers"]).status_code == 200
        return signed["key"]
    created = sign(store, batch, "create", body)
    response = fake.send("POST", created["url"], headers=created["headers"])
    upload_id = response.text.split("<UploadId>")[1].split("<")[0]
    key = created["key"]
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    parts = []
    for n, start in enumerate(range(0, len(data), PART_BYTES), start=1):
        body = {"key": key, "uploadId": upload_id, "partNumber": n, **sealed}
        signed = sign(store, batch, "part", body)
        assert fake.send("PUT", signed["url"], data[start : start + PART_BYTES]).status_code == 200
        parts.append(n)
    done = sign(store, batch, "complete", {"key": key, "uploadId": upload_id})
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
    assert _only_markers(fake)


@pytest.mark.asyncio
async def test_a_batch_of_many_files_and_a_zip_is_listed_and_used_one_by_one():
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    photos = {f"photos/SKU-{i}.jpg": bytes([i]) * (1000 + i) for i in range(3)}
    archive = _zip(photos)
    _drop(store, fake, batch, "a.pdf", PDF)
    _drop(store, fake, batch, "a.pdf", PDF + b"2")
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
    assert len([k for k in fake.objects if "/_used/" not in k]) == 1  # the zip went too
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
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    other, _ = store.ask_page("bob", "call")
    key = sign(store, batch, "put", {"name": "a.pdf", "size": 10})["key"]
    assert key.startswith(store.page_payload(batch).prefix) and key.endswith("/a.pdf")
    foreign = sign(store, other, "put", {"name": "b", "size": 1})["key"]
    with pytest.raises(Refused) as e:
        sign(store, batch, "part", {"key": foreign, "uploadId": "u", "partNumber": 1})
    assert (e.value.status, e.value.reason) == (403, "bad_key")
    with pytest.raises(Refused) as e:
        sign(store, batch, "complete", {"key": "uploads/x/y/z/a", "uploadId": "u"})
    assert e.value.reason == "bad_key"
    with pytest.raises(Refused) as e:
        sign(store, batch, "rename", {"key": key, "uploadId": "u"})
    assert (e.value.status, e.value.reason) == (404, "unknown_operation")
    with pytest.raises(Refused) as e:
        sign(store, batch, "put", {"name": "c"})
    assert e.value.reason == "bad_request"


def test_only_a_page_token_signs():
    store, _ = _store()
    state, _ = store.ask("alice", "c", [_file()])
    with pytest.raises(Refused) as e:
        sign(store, state, "put", {"name": "a.pdf", "size": 10})
    assert (e.value.status, e.value.reason) == (401, "malformed")
    batch, _ = store.ask_page("alice", "c")
    with pytest.raises(UploadRefused, match="expired"):
        store._open(batch, "s", "alice")  # and a page token is no state


def test_a_size_bound_put_and_a_part_go_to_the_bucket_signed():
    store, fake = _store()
    batch, _ = store.ask_page("alice", "call")
    signed = sign(store, batch, "put", {"name": "a.pdf", "size": len(PDF)})
    assert signed["headers"] == {"x-amz-acl": "private"}
    assert "x-amz-acl" in _signed_headers(signed["url"])
    headers = signed["headers"]
    assert fake.send("PUT", signed["url"], PDF + b"x", headers).status_code == 403  # wrong size
    assert fake.send("PUT", signed["url"], PDF).status_code == 403  # no x-amz-acl
    assert fake.send("PUT", signed["url"], PDF, headers).status_code == 200
    assert fake.objects[signed["key"]] == PDF


def test_sizes_are_capped_per_file_and_per_batch():
    store, _ = _store(max_batch_bytes=60 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    with pytest.raises(Refused) as e:
        sign(store, batch, "put", {"name": "a.pdf", "size": 26 * 1024 * 1024})
    assert (e.value.status, e.value.reason) == (413, "too_large")
    assert "only a zip" in e.value.detail
    sign(store, batch, "create", {"name": "a.zip", "size": 40 * 1024 * 1024})
    with pytest.raises(Refused) as e:
        sign(store, batch, "create", {"name": "b.zip", "size": 30 * 1024 * 1024})
    assert e.value.reason == "over_budget" and "over its" in e.value.detail
    with pytest.raises(Refused) as e:
        sign(store, batch, "create", {"name": "c.zip", "size": 61 * 1024 * 1024})
    assert e.value.reason == "too_large"


def test_an_aborted_upload_gives_its_bytes_back():
    store, fake = _store(max_batch_bytes=60 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    created = sign(store, batch, "create", {"name": "a.zip", "size": 40 * 1024 * 1024})
    sign(store, batch, "abort", {"key": created["key"], "uploadId": "u"})
    sign(store, batch, "create", {"name": "b.zip", "size": 40 * 1024 * 1024})


def test_complete_measures_the_parts_and_aborts_an_upload_over_the_cap():
    store, fake = _store(max_batch_bytes=12 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    created = sign(store, batch, "create", {"name": "a.zip", "size": 9 * 1024 * 1024})
    assert created["headers"] == {"x-amz-acl": "private"}
    assert "x-amz-acl" in _signed_headers(created["url"])
    assert fake.send("POST", created["url"]).status_code == 403  # no x-amz-acl
    response = fake.send("POST", created["url"], headers=created["headers"])
    upload_id = response.text.split("<UploadId>")[1].split("<")[0]
    sealed = {"size": created["size"], "sizeSig": created["sizeSig"]}
    body = {"key": created["key"], "uploadId": upload_id, **sealed}
    with pytest.raises(Refused):  # 9 MiB is two parts; a third is not signed
        sign(store, batch, "part", {**body, "partNumber": 3})
    for n in (1, 2, 3):  # parts sent around the signer: what arrived is measured at complete
        url = store.signer.bucket.sign_part(created["key"], upload_id, n, 600)
        fake.send("PUT", url, b"p" * (7 * 1024 * 1024))
    with pytest.raises(Refused) as e:
        sign(store, batch, "complete", {"key": created["key"], "uploadId": upload_id})
    assert e.value.reason in ("too_large", "over_budget")
    assert upload_id not in fake.uploads  # aborted


def test_an_expired_batch_signs_nothing():
    now = [1000.0]
    store, _ = _store(clock=lambda: now[0], ttl_seconds=60)
    batch, _ = store.ask_page("alice", "call")
    now[0] += 61
    with pytest.raises(UploadRefused, match="expired"):
        store.page_payload(batch)
    with pytest.raises(Refused) as e:
        sign(store, batch, "put", {"name": "a.pdf", "size": 10})
    assert (e.value.status, e.value.reason) == (401, "expired")


def test_a_restart_counts_the_batch_again_from_the_bucket():
    store, fake = _store(max_batch_bytes=30 * 1024 * 1024)
    batch, _ = store.ask_page("alice", "call")
    _drop(store, fake, batch, "a.zip", b"z" * (20 * 1024 * 1024))
    again, _ = _store(fake, max_batch_bytes=30 * 1024 * 1024)
    with pytest.raises(Refused) as e:
        sign(again, batch, "create", {"name": "b.zip", "size": 20 * 1024 * 1024})
    assert e.value.reason == "over_budget"


def test_the_token_secret_keeps_its_label():
    """Rotating it would end every open batch; it is derived as it always was."""
    import hashlib
    import hmac

    from mcp_server_odoo.upload_tokens import token_secret

    want = hmac.new(b"k", b"odoo-mcp-pro upload tokens v1", hashlib.sha256).digest()
    assert token_secret("k") == want


@pytest.mark.asyncio
async def test_listing_pages_through_a_long_batch():
    store, fake = _store(FakeS3(page_size=2))
    batch, _ = store.ask_page("alice", "call")
    for i in range(5):
        _drop(store, fake, batch, f"f{i}.txt", b"t" * (i + 1))
    assert len(await store.batch_files(batch, "alice")) == 5


def test_the_curl_for_a_bucket_sends_the_signed_acl():
    """A client without the files extension runs the curl: it must carry x-amz-acl."""
    store, fake = _store()
    state, targets = store.ask("alice", "c", [_file()])
    link = upload_link(state, targets[0], _file()).structured_content
    assert link["upload_headers"] == targets[0]["headers"]
    # Not this server's host: a sandbox may allow that one and block the bucket.
    assert f"blocks {urlsplit(targets[0]['url']).hostname}," in link["message"]
    args = shlex.split(link["curl"])
    sent = dict(args[i + 1].split(": ", 1) for i, a in enumerate(args) if a == "-H")
    assert sent == {"Content-Type": "application/pdf", "x-amz-acl": "private"}
    assert fake.send("PUT", args[-1], PDF, sent).status_code == 200
