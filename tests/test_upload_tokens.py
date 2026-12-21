"""Upload tokens carry the state (ADR 0005, decision 5); the caps count signed bytes."""

import pytest

from mcp_server_odoo.upload_tokens import (
    SignedBytes,
    batch_prefix,
    file_key,
    owner_id,
    parse_file_key,
    safe_file_name,
    seal,
    token_secret,
    unseal,
    used_marker,
)
from mcp_server_odoo.uploads import UploadRefused

SECRET = token_secret("bucket-secret")


def test_a_sealed_token_opens_with_the_same_secret_only():
    token = seal(SECRET, {"k": "b", "o": "x", "b": "y", "e": 2000})
    assert unseal(SECRET, token, "b", 1000)["o"] == "x"
    with pytest.raises(UploadRefused):
        unseal(token_secret("another"), token, "b", 1000)


def test_the_token_is_one_url_safe_word_the_access_log_redacts_whole():
    from mcp_server_odoo.downloads import _TOKEN_IN_PATH

    token = seal(SECRET, {"k": "b", "o": "x" * 24, "b": "y" * 24, "e": 2_000_000_000})
    assert _TOKEN_IN_PATH.sub(r"\1<t>", f"GET /uploads/{token}/s3/put") == "GET /uploads/<t>/s3/put"


@pytest.mark.parametrize("now,kind", [(2000, "b"), (3000, "b"), (1000, "s")])
def test_expired_or_other_kind_is_refused(now, kind):
    token = seal(SECRET, {"k": "b", "o": "x", "b": "y", "e": 2000})
    with pytest.raises(UploadRefused, match="expired"):
        unseal(SECRET, token, kind, now)


def test_a_tampered_token_is_refused():
    token = seal(SECRET, {"k": "b", "o": "x", "b": "y", "e": 2000})
    flipped = token[:10] + ("A" if token[10] != "A" else "B") + token[11:]
    for bad in (flipped, token[:-2], "short", "x" * 50, token + "!"):
        with pytest.raises(UploadRefused):
            unseal(SECRET, bad, "b", 1000)


def test_keys_carry_the_size_and_only_a_file_name():
    prefix = batch_prefix({"o": owner_id("alice"), "b": "batch1"})
    assert prefix.startswith("uploads/") and "alice" not in prefix
    key = file_key(prefix, "ref-1", 1234, "../photos/../a.jpg")
    assert parse_file_key(prefix, key) == (1234, "a.jpg")
    assert parse_file_key("uploads/other/", key) is None
    assert parse_file_key(prefix, used_marker(prefix, "a.zip/x.jpg")) is None
    assert file_key(prefix, "ref-1", 1, "a") == file_key(prefix, "ref-1", 1, "a")
    assert safe_file_name("C:\\tmp\\.hidden\x00.pdf") == "hidden.pdf"
    assert safe_file_name("") == "file"


def _ledger(clock=lambda: 0):
    return SignedBytes(per_batch=100, per_owner=150, total=200, clock=clock)


def test_caps_count_what_was_signed_for_per_batch_owner_and_in_all():
    ledger = _ledger()
    assert ledger.reserve("k1", "alice", "b1", 90, 10) is None
    assert "over its" in ledger.reserve("k2", "alice", "b1", 20, 10)
    assert ledger.reserve("k2", "alice", "b2", 60, 10) is None
    assert "too many uploads" in ledger.reserve("k3", "alice", "b3", 1, 10)
    assert ledger.reserve("k4", "bob", "b4", 50, 10) is None
    assert "server is taking in" in ledger.reserve("k5", "carol", "b5", 1, 10)
    ledger.release("k1")
    assert ledger.reserve("k5", "carol", "b5", 1, 10) is None


def test_signing_the_same_key_again_counts_once():
    ledger = _ledger()
    assert ledger.reserve("k1", "alice", "b1", 90, 10) is None
    assert ledger.reserve("k1", "alice", "b1", 90, 10) is None
    assert ledger.held("alice") == 90


def test_counts_end_with_their_batch_and_a_seen_batch_is_seeded_once():
    now = [0]
    ledger = _ledger(lambda: now[0])
    assert not ledger.seen("b1")
    ledger.seed("alice", "b1", [("k1", 40), ("k2", 40)], 10)
    assert ledger.seen("b1") and ledger.held() == 80
    now[0] = 11
    assert ledger.held() == 0 and not ledger.seen("b1")
