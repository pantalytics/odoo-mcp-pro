"""The upload store and its route: what a client sending a file meets.

The rules are the client's (Claude's connector docs, "Files"): the state is
tied to the person, the tool and its arguments, used once, expired after
about an hour; a file is taken whole at the size announced, once; a 2xx only
when it is stored; a wrong file on the retry is refused, never run.
"""

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from mcp_server_odoo.downloads import FILES_EXTENSION, FilesExtension, sha256_digest
from mcp_server_odoo.server import create_fastmcp_app
from mcp_server_odoo.uploads import (
    UploadRefused,
    UploadStore,
    call_fingerprint,
    client_accepts_uploads,
    upload_meta,
    upload_route,
)

PDF = b"%PDF-1.7\n" + b"q" * 300


def _file(data=PDF, digest=True, **extra):
    file = {"id": "file-1", "name": "bon.pdf", "mimeType": "application/pdf", "size": len(data)}
    if digest:
        file["digest"] = {"algorithm": "sha-256", "value": sha256_digest(data)}
    file.update(extra)
    return file


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def _token(target):
    return target["url"].rsplit("/", 1)[1]


def test_a_target_per_file_with_its_type():
    store = UploadStore("https://mcp.example.com/")
    state, targets = store.ask("sub", "call", [_file()])

    assert state
    assert targets == [
        {
            "fileId": "file-1",
            "url": targets[0]["url"],
            "headers": {"Content-Type": "application/pdf"},
            "credentials": "omit",
        }
    ]
    assert targets[0]["url"].startswith("https://mcp.example.com/uploads/")
    assert upload_meta(targets) == {FILES_EXTENSION: {"uploads": targets}}


def test_the_bytes_come_back_once_for_the_call_that_asked():
    store = UploadStore("https://mcp.example.com")
    state, targets = store.ask("sub", "call", [_file()])
    assert store.receive(_token(targets[0]), PDF) is None

    assert store.take(state, "sub", "call") == {"file-1": PDF}
    with pytest.raises(UploadRefused, match="^already_used: This upload was already used") as e:
        store.take(state, "sub", "call")
    assert e.value.reason == "already_used"


@pytest.mark.parametrize(
    "owner,call,match",
    [("someone-else", "call", "another call"), ("sub", "other-call", "another call")],
)
def test_a_state_is_refused_to_another_person_or_call(owner, call, match):
    store = UploadStore("https://mcp.example.com")
    state, targets = store.ask("sub", "call", [_file()])
    store.receive(_token(targets[0]), PDF)

    with pytest.raises(UploadRefused, match=match):
        store.take(state, owner, call)


def test_a_file_that_did_not_arrive_or_does_not_match_is_refused():
    store = UploadStore("https://mcp.example.com")
    state, _targets = store.ask("sub", "call", [_file()])
    with pytest.raises(UploadRefused, match="not arrived yet"):
        store.take(state, "sub", "call")

    wrong = b"%PDF-1.7\n" + b"x" * 300
    state, targets = store.ask("sub", "call", [_file()])
    store.receive(_token(targets[0]), wrong)
    with pytest.raises(UploadRefused, match="digest"):
        store.take(state, "sub", "call")


def test_without_a_digest_the_size_is_the_check():
    store = UploadStore("https://mcp.example.com")
    state, targets = store.ask("sub", "call", [_file(digest=False)])
    assert (
        store.receive(_token(targets[0]), PDF[:-1])
        == f"expected {len(PDF)} bytes, got {len(PDF) - 1}"
    )
    assert store.receive(_token(targets[0]), PDF) is None
    assert store.take(state, "sub", "call") == {"file-1": PDF}


def test_a_state_expires_after_the_hour():
    clock = Clock()
    store = UploadStore("https://mcp.example.com", clock=clock)
    state, targets = store.ask("sub", "call", [_file()])
    clock.now += 3601

    assert store.receive(_token(targets[0]), PDF) == "unknown"
    with pytest.raises(UploadRefused, match="expired"):
        store.take(state, "sub", "call")


def test_too_much_waiting_at_once_is_refused():
    store = UploadStore("https://mcp.example.com", max_pending_bytes=500)
    store.ask("sub", "call-1", [_file()])
    with pytest.raises(UploadRefused, match="too many files"):
        store.ask("other", "call-2", [_file()])


def test_one_person_cannot_fill_the_room_for_everybody():
    store = UploadStore("https://mcp.example.com", max_pending_per_owner=500)
    store.ask("sub", "call-1", [_file()])
    with pytest.raises(UploadRefused, match="too many uploads waiting"):
        store.ask("sub", "call-2", [_file()])
    store.ask("someone-else", "call-3", [_file()])  # others are not held up


def test_asking_again_for_the_same_call_replaces_the_earlier_ask():
    store = UploadStore("https://mcp.example.com", max_pending_per_owner=500)
    first, _ = store.ask("sub", "call", [_file()])
    second, targets = store.ask("sub", "call", [_file()])

    with pytest.raises(UploadRefused, match="expired or does not exist"):
        store.take(first, "sub", "call")
    store.receive(_token(targets[0]), PDF)
    assert store.take(second, "sub", "call") == {"file-1": PDF}


def _client(store):
    return TestClient(Starlette(routes=[upload_route(store)]))


def test_the_route_takes_the_file_whole_and_once():
    store = UploadStore("https://mcp.example.com")
    _state, targets = store.ask("sub", "call", [_file()])
    client = _client(store)
    path = f"/uploads/{_token(targets[0])}"

    assert client.put(path, content=PDF).status_code == 204
    assert client.put(path, content=PDF).status_code == 409
    assert client.put("/uploads/nope", content=PDF).status_code == 404


def test_the_route_refuses_more_or_less_than_announced():
    store = UploadStore("https://mcp.example.com")
    _state, targets = store.ask("sub", "call", [_file()])
    client = _client(store)
    path = f"/uploads/{_token(targets[0])}"

    assert client.put(path, content=PDF + b"extra").status_code == 413
    assert client.put(path, content=PDF[:10]).status_code == 400
    assert client.put(path, content=PDF).status_code == 204


def test_get_shows_the_page_and_other_methods_are_refused():
    store = UploadStore("https://mcp.example.com")
    _state, targets = store.ask("sub", "call", [_file()])
    client = _client(store)
    path = f"/uploads/{_token(targets[0])}"

    page = client.get(path)
    assert page.status_code == 200
    assert 'data-state="open"' in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    # the brand (Murecho, logo) is in the page itself, so it asks no other host
    assert "{{" not in page.text and "\u2014" not in page.text
    assert "font/woff2;base64," in page.text and 'src="data:image/png;base64,' in page.text
    assert "font-src data:; img-src data:;" in page.headers["content-security-policy"]
    assert client.post(path, content=PDF).status_code == 405
    client.put(path, content=PDF)
    assert 'data-state="gone"' in client.get(path).text
    assert 'data-state="gone"' in client.get("/uploads/nope").text


def test_the_fingerprint_follows_the_arguments():
    a = call_fingerprint("file_upload", {"model": "x", "record_id": 1})
    assert a == call_fingerprint("file_upload", {"record_id": 1, "model": "x"})
    assert a != call_fingerprint("file_upload", {"model": "x", "record_id": 2})


def _ctx(extensions):
    return SimpleNamespace(client_capabilities=SimpleNamespace(extensions=extensions))


@pytest.mark.parametrize(
    "ctx,expected",
    [
        (None, False),
        (_ctx({}), False),
        (_ctx({FILES_EXTENSION: {"download": {}}}), False),
        (_ctx({FILES_EXTENSION: {"upload": {}}}), True),
    ],
)
def test_only_a_declared_upload_gets_a_target(ctx, expected):
    assert client_accepts_uploads(ctx) is expected


def test_upload_is_advertised_only_where_the_route_is():
    assert FilesExtension().settings() == {}
    assert FilesExtension(upload=True).settings() == {"upload": {}}
    assert create_fastmcp_app()._lowlevel_server.extensions[FILES_EXTENSION] == {}
    app = create_fastmcp_app(file_uploads=True)
    assert app._lowlevel_server.extensions[FILES_EXTENSION] == {"upload": {}}


def test_an_early_retry_leaves_the_page_open():
    store = UploadStore("https://mcp.example.com")
    state, page = store.ask_page("sub", "call")
    with pytest.raises(UploadRefused, match="not arrived yet"):
        store.take_received(state, "sub", "call")

    token = page.rsplit("/", 1)[1]
    assert store.receive(token, PDF, name="a.pdf", mime_type="application/pdf") is None
    got = store.take_received(state, "sub", "call")["page"]
    assert (got.data, got.name) == (PDF, "a.pdf")


def test_several_pages_may_be_open_at_once():
    from mcp_server_odoo.uploads import MAX_OPEN_PAGES_PER_OWNER

    store = UploadStore("https://mcp.example.com")
    for n in range(MAX_OPEN_PAGES_PER_OWNER):
        store.ask_page("sub", f"call-{n}")
    with pytest.raises(UploadRefused, match="too many upload pages"):
        store.ask_page("sub", "one-more")
    store.ask("sub", "with-a-file", [_file()])  # a described file is weighed apart
