# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""What an object-storage upload remembers, and where it keeps it (ADR 0005).

Decision 5: state lives in the token, not in the process. The token is the
shared library's (``odoo_open_file_upload.tokens``): owner, key prefix,
expiry and the batch's byte budget, signed with HMAC-SHA256, plus this
package's own fields in its ``extra`` (the kind, and for a files-extension
state the call and its files). A restart or a blue-green swap loses nothing:
the next process checks the same token with the same secret and finds the
same objects in the bucket. The secret is derived from the bucket's own
secret key, the one secret every process of a deployment already shares;
rotating that key ends every open batch, which is what rotating a key
should do.

What is MCP-specific stays here: who an upload belongs to as it appears in a
key, where a batch lives, the key of a files-extension file, the marker of a
used zip member, and ``SignedBytes``, the caps counted on bytes signed for
(ADR "Limits"). Losing that count on a restart loses no upload, and a batch
is counted again from the bucket the first time it is seen after one.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Optional, Tuple

from odoo_open_file_upload.signer import safe_name

KEY_ROOT = "uploads/"
USED_DIR = "_used/"
_FILE_KEY = re.compile(r"^([0-9a-f]{16})/([^/]+)$")


def token_secret(bucket_secret_key: str) -> bytes:
    """The upload-token key, kept apart from the signing key it comes from."""
    return hmac.new(
        bucket_secret_key.encode("utf-8"), b"odoo-mcp-pro upload tokens v1", hashlib.sha256
    ).digest()


def owner_id(subject: str) -> str:
    """Who an upload belongs to, as it appears in a key: never the subject itself."""
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:24]


def batch_prefix(owner: str, batch: str) -> str:
    """Every object of one upload lives below this, and nothing else does."""
    return f"{KEY_ROOT}{owner}/{batch}/"


def file_key(prefix: str, ref: str, name: str) -> str:
    """``<prefix><id>/<name>``, the shape the library's signer gives a dropped
    file too; ``ref`` (a files-extension file id) makes the id repeatable."""
    fid = hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}{fid}/{safe_name(name)}"


def parse_file_key(prefix: str, key: str) -> Optional[Tuple[str, str]]:
    """(id, name) of a file key below ``prefix``, else None (a marker, say)."""
    if not key.startswith(prefix):
        return None
    match = _FILE_KEY.match(key[len(prefix) :])
    return (match.group(1), match.group(2)) if match else None


def used_marker(prefix: str, name: str) -> str:
    """The empty object that records a zip member as used."""
    return f"{prefix}{USED_DIR}{hashlib.sha256(name.encode('utf-8')).hexdigest()[:32]}"


@dataclass
class _Signed:
    owner: str
    batch: str
    size: int
    expires_at: float


class SignedBytes:
    """Bytes signed for and not yet used, per batch, per owner and in all."""

    def __init__(
        self,
        *,
        per_batch: int,
        per_owner: int,
        total: int,
        clock: Callable[[], float] = time.time,
    ):
        self.per_batch = per_batch
        self.per_owner = per_owner
        self.total = total
        self._clock = clock
        self._entries: Dict[str, _Signed] = {}
        self._seen: Dict[str, float] = {}

    def _expire(self) -> None:
        now = self._clock()
        for key in [k for k, v in self._entries.items() if v.expires_at <= now]:
            del self._entries[key]
        for batch in [b for b, exp in self._seen.items() if exp <= now]:
            del self._seen[batch]

    def seen(self, batch: str) -> bool:
        self._expire()
        return batch in self._seen

    def seed(self, owner: str, batch: str, objects: Iterable[Tuple[str, int]], expires_at: float):
        """Count what a batch already holds, the first time this process sees it."""
        self._seen[batch] = expires_at
        for key, size in objects:
            self._entries.setdefault(key, _Signed(owner, batch, size, expires_at))

    def reserve(
        self, key: str, owner: str, batch: str, size: int, expires_at: float
    ) -> Optional[str]:
        """Count ``size`` for ``key``; None, or why it is refused.

        Idempotent per key: a retry signs the same key again and is not
        counted twice.
        """
        self._expire()
        if key in self._entries:
            return None
        live = list(self._entries.values())
        if sum(e.size for e in live if e.batch == batch) + size > self.per_batch:
            return f"this upload is over its {self.per_batch // (1024 * 1024)} MB"
        if sum(e.size for e in live if e.owner == owner) + size > self.per_owner:
            return "you have too many uploads waiting; let your assistant use them first"
        if sum(e.size for e in live) + size > self.total:
            return "the server is taking in too many files right now; try again later"
        self._entries[key] = _Signed(owner, batch, size, expires_at)
        return None

    def release(self, key: str) -> None:
        self._entries.pop(key, None)

    def held(self, owner: Optional[str] = None) -> int:
        self._expire()
        return sum(e.size for e in self._entries.values() if owner in (None, e.owner))
