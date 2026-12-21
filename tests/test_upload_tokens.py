"""What the upload tokens carry (ADR 0005, decision 5), and the caps on signed bytes.

The token itself is odoo-open-file-upload's (tested there); here: the
secret it is signed with, how this package's keys look, and that the access
log redacts a whole token.
"""

import hashlib
import hmac

from odoo_open_file_upload import issue

from mcp_server_odoo.upload_tokens import (
    SignedBytes,
    batch_prefix,
    file_key,
    owner_id,
    parse_file_key,
    token_secret,
    used_marker,
)

SECRET = token_secret("bucket-secret")


def test_the_secret_is_derived_from_the_bucket_key_under_its_label():
    label = b"odoo-mcp-pro upload tokens v1"
    assert SECRET == hmac.new(b"bucket-secret", label, hashlib.sha256).digest()
    assert token_secret("another") != SECRET


def test_the_access_log_redacts_the_whole_token():
    from mcp_server_odoo.downloads import _TOKEN_IN_PATH

    prefix = batch_prefix(owner_id("alice"), "b" * 24)
    token = issue(SECRET, owner="x", prefix=prefix, max_total_bytes=1, ttl=60, extra={"k": "b"})
    assert "." in token
    line = f"GET /uploads/{token}/s3/put HTTP/1.1"
    assert _TOKEN_IN_PATH.sub(r"\1<t>", line) == "GET /uploads/<t>/s3/put HTTP/1.1"
    assert _TOKEN_IN_PATH.sub(r"\1<t>", f"/uploads/{token}") == "/uploads/<t>"


def test_keys_carry_only_a_file_name_and_never_the_subject():
    prefix = batch_prefix(owner_id("alice"), "batch1")
    assert prefix.startswith("uploads/") and "alice" not in prefix
    key = file_key(prefix, "ref-1", "../photos/../a.jpg")
    fid, name = parse_file_key(prefix, key)
    assert name == "a.jpg" and len(fid) == 16
    assert parse_file_key("uploads/other/", key) is None
    assert parse_file_key(prefix, used_marker(prefix, "a.zip/x.jpg")) is None
    assert file_key(prefix, "ref-1", "a") == file_key(prefix, "ref-1", "a")
    assert parse_file_key(prefix, file_key(prefix, "r", "C:\\tmp\\x\x00.pdf"))[1] == "x.pdf"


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
