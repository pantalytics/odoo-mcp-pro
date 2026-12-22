# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Uploads into an S3-compatible bucket, the server only signing (ADR 0005).

``S3UploadStore`` answers the same calls ``uploads.UploadStore`` answers
(``ask``, ``ask_page``, ``take``, ``take_received``), so ``file_upload``
works with either, and adds batches: the upload page drops many files or a
zip into one key prefix, ``file_batch_list`` shows them, and ``file_upload`` /
``binary_field_set`` take them one at a time.

The bucket, the signing, the tokens, the page's signing calls and the
ranged zip reads are the shared ``odoo-open-file-upload`` library's
(``Bucket``, ``issue``/``verify``, ``Signer``, ``zip_ranged``). What is this
package's own is the MCP layer on top:

- The files extension's target is a presigned PUT, bound to the announced
  size (``content-length`` is signed). The retry reads the object back,
  checks it, writes it, deletes it.
- The upload page signs through ``/uploads/{token}/s3/`` (upload_s3_routes)
  with ``BatchSigner``: the library's ``Signer`` plus this server's caps
  (one file into Odoo, only a zip larger; per person and in all).
- Batches as the AI works through them (upload_batch_files).

Pick the store with ``upload_store(public_url, settings)``: with bucket
settings this one, without them the in-memory store, exactly as before.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import secrets
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from odoo_open_file_upload import (
    Bucket,
    BucketError,
    Grant,
    Signer,
    SignRefused,
    TokenRefused,
    issue,
    verify,
)
from odoo_open_file_upload.bucket import PRIVATE

from .downloads import sha256_digest
from .s3_sign import S3Settings
from .sizes import size_words
from .upload_batch_files import BatchFile, consume, find, list_batch, read_file
from .upload_tokens import (
    SignedBytes,
    batch_prefix,
    file_key,
    owner_id,
    token_secret,
    used_marker,
)
from .uploads import (
    ALREADY_USED,
    MAX_UPLOAD_BYTES,
    NOT_ARRIVED,
    UPLOAD_PATH,
    UPLOAD_TTL_SECONDS,
    Received,
    UploadRefused,
    UploadStore,
    file_digest,
)

_TAKEN = "taken"
"""The used marker a files-extension state leaves when its files are taken."""

BATCH_TTL_SECONDS = 12 * 3600
"""How long a batch can be used: long enough to work through a thousand
files, inside the bucket's one-day lifecycle rule."""

MAX_BATCH_BYTES = 10 * 1024**3
"""One batch: many files or one zip, up to 10 GiB (owner, 2026-12-22; ADR "Limits")."""

MAX_SIGNED_PER_OWNER = 2 * MAX_BATCH_BYTES
"""What one person may have signed for and not yet used."""

MAX_SIGNED_TOTAL = 20 * MAX_BATCH_BYTES
"""All of it at once, everybody together."""

PART_BYTES = 8 * 1024 * 1024
"""Files over this go up in parts (the page's ``multipartFrom``)."""

MAX_BATCH_FILES = 1000
"""Files one page takes per batch (a zip counts as one)."""

_GONE = "This upload has expired or does not exist; call the tool again"


class BatchSigner(Signer):
    """The library's signer for the upload page, with this server's caps.

    Only a page token signs. A file over what one call can put into Odoo
    must be a zip. Every new file is counted against ``SignedBytes`` (per
    batch, per person, in all) before its URL leaves, so uploads in flight
    count too; the library itself checks what is already stored.
    """

    def __init__(self, store: "S3UploadStore"):
        super().__init__(
            store.bucket,
            store._secret,
            max_file_bytes=store.max_batch_bytes,
            url_expires=UPLOAD_TTL_SECONDS,
            clock=store._clock,
        )
        self.store = store

    def grant(self, token: str) -> Grant:
        grant = super().grant(token)
        if grant.extra.get("k") != "b":
            raise TokenRefused("malformed")
        return grant

    def _new_file(self, operation: str, token: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        grant = self.grant(token)
        size, name = body.get("size"), str(body.get("name") or "")
        if isinstance(size, int) and size > MAX_UPLOAD_BYTES and not name.lower().endswith(".zip"):
            raise SignRefused("too_large", f"over {MAX_UPLOAD_BYTES // 1048576} MB; only a zip")
        self.store.seed(grant)
        signed = getattr(super(), operation)(token, body)
        refused = self.store.ledger.reserve(
            signed["key"], grant.owner, grant.prefix, int(size), grant.expires_at
        )
        if refused:
            raise SignRefused("over_budget", refused)
        return signed

    def put(self, token: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        return self._new_file("put", token, body)

    def create(self, token: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        return self._new_file("create", token, body)

    def abort(self, token: str, body: Mapping[str, Any]) -> Dict[str, Any]:
        signed = super().abort(token, body)
        self.store.ledger.release(str(body.get("key")))
        return signed


class S3UploadStore:
    """Upload states and batches in a bucket, behind signed tokens."""

    object_storage = True
    """What ``upload_route`` and the tools look at to tell the stores apart."""

    def __init__(
        self,
        public_url: str,
        settings: S3Settings,
        *,
        bucket: Optional[Bucket] = None,
        ttl_seconds: int = BATCH_TTL_SECONDS,
        max_batch_bytes: int = MAX_BATCH_BYTES,
        max_signed_per_owner: int = MAX_SIGNED_PER_OWNER,
        max_signed_total: int = MAX_SIGNED_TOTAL,
        clock: Callable[[], float] = time.time,
    ):
        if not public_url or not public_url.startswith(("https://", "http://")):
            raise ValueError("public_url must be the server's http(s) address")
        self.public_url = public_url.rstrip("/")
        self.settings = settings
        self.bucket = bucket or settings.open_bucket()
        self.ttl_seconds = ttl_seconds
        self.max_batch_bytes = max_batch_bytes
        self._clock = clock
        self._secret = token_secret(settings.secret_key)
        self.ledger = SignedBytes(
            per_batch=max_batch_bytes,
            per_owner=max_signed_per_owner,
            total=max_signed_total,
            clock=clock,
        )
        self.signer = BatchSigner(self)

    @property
    def bucket_origin(self) -> str:
        """Where the browser sends the bytes, for the page's CSP."""
        scheme, rest = self.bucket.url().split("://", 1)
        return f"{scheme}://{rest.split('/', 1)[0]}"

    # --- tokens ------------------------------------------------------------

    def _issue(self, kind: str, owner: str, **extra: Any) -> Tuple[str, Grant]:
        oid = owner_id(owner)
        token = issue(
            self._secret,
            owner=oid,
            prefix=batch_prefix(oid, secrets.token_hex(12)),
            max_total_bytes=self.max_batch_bytes,
            ttl=self.ttl_seconds,
            now=self._clock(),
            extra={"k": kind, **extra},
        )
        return token, self._open(token, kind)

    def _open(self, token: str, kind: str, owner: Optional[str] = None) -> Grant:
        """The grant of a token this server made for ``kind``, still valid.

        Anything else, tampered, expired or of another kind, is one refusal:
        a caller learns nothing from the difference.
        """
        try:
            grant = verify(self._secret, token, now=self._clock())
        except (TokenRefused, ValueError):
            raise UploadRefused(_GONE) from None
        if grant.extra.get("k") != kind:
            raise UploadRefused(_GONE)
        if owner is not None and grant.owner != owner_id(owner):
            raise UploadRefused("This upload belongs to someone else")
        return grant

    def page_payload(self, token: str) -> Grant:
        """The batch a page token opens. Raises ``UploadRefused`` when invalid."""
        return self._open(token, "b")

    def _now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self._clock(), dt.timezone.utc)

    # --- the files extension (UploadStore's calls) -------------------------

    def ask(self, owner: str, call: str, files: List[Dict[str, Any]]) -> Tuple[str, list]:
        """Presigned PUTs for ``files``. Returns (request_state, upload targets)."""
        entries = [[str(f["id"]), int(f["size"]), file_digest(f)] for f in files]
        for file_id, size, _ in entries:
            if not 0 < size <= MAX_UPLOAD_BYTES:
                raise UploadRefused(
                    f"File {file_id} must be between 1 byte and {size_words(MAX_UPLOAD_BYTES)}"
                )
        state, grant = self._issue("s", owner, c=call, f=entries)
        targets = []
        for (file_id, size, _), f in zip(entries, files, strict=True):
            key = file_key(grant.prefix, file_id, "file")
            refused = self.ledger.reserve(key, grant.owner, grant.prefix, size, grant.expires_at)
            if refused:
                raise UploadRefused(refused[0].upper() + refused[1:])
            url = self.bucket.presign_put(
                key,
                min(UPLOAD_TTL_SECONDS, self.ttl_seconds),
                content_length=size,
                now=self._now(),
            )
            targets.append(
                {
                    "fileId": file_id,
                    "url": url,
                    # x-amz-acl is signed into the URL: without it the bucket
                    # refuses the PUT. Content-Type is not signed, only sent.
                    "headers": {
                        "Content-Type": f.get("mimeType") or "application/octet-stream",
                        **PRIVATE,
                    },
                    "credentials": "omit",
                }
            )
        return state, targets

    def ask_page(self, owner: str, call: str) -> Tuple[str, str]:
        """A batch and the page its files are dropped on. Returns (batch, page URL).

        The batch id is also the page's token: the page signs only into its
        batch's prefix, and only its owner can use what lands there.
        """
        token, _ = self._issue("b", owner)
        return token, f"{self.public_url}{UPLOAD_PATH.format(token=token)}"

    async def take(self, state_id: str, owner: str, call: str) -> Dict[str, bytes]:
        grant = self._open(state_id, "s", owner)
        if grant.extra.get("c") != call:
            raise UploadRefused("This upload belongs to another call")
        return await asyncio.to_thread(self._take_sync, grant)

    def _take_sync(self, grant: Grant) -> Dict[str, bytes]:
        files: Dict[str, bytes] = {}
        keys = []
        # Before any object is read: a presigned PUT can be repeated within
        # its hour, so a used state must never read what a second PUT left.
        if self._exists(used_marker(grant.prefix, _TAKEN)):
            raise UploadRefused(ALREADY_USED, "already_used")
        for file_id, _size, _digest in grant.extra["f"]:
            key = file_key(grant.prefix, file_id, "file")
            try:
                data = b"".join(self.bucket.open_stream(key))
            except BucketError as e:
                if e.reason != "not_found":
                    raise
                raise UploadRefused(NOT_ARRIVED, "not_arrived") from None
            keys.append(key)
            files[file_id] = data
        try:
            for file_id, size, digest in grant.extra["f"]:
                if len(files[file_id]) != size:
                    raise UploadRefused(f"File {file_id} is not the size announced")
                if digest and sha256_digest(files[file_id]) != digest:
                    raise UploadRefused(f"File {file_id} does not match its digest")
            # The objects go below; this empty one says they were used. It is
            # what keeps a second PUT out, so without it nothing is handed out.
            try:
                self.bucket.put(used_marker(grant.prefix, _TAKEN), b"")
            except BucketError as e:
                raise UploadRefused(
                    "The upload storage did not answer; call again in a moment"
                ) from e
        finally:
            self._forget(keys)
        return files

    async def take_received(self, state_id: str, owner: str, call: str) -> Dict[str, Received]:
        """The page's one file, for a ``file_upload`` called again with its ``upload_id``.

        A batch of more than one file (or a zip) is worked through with
        ``file_batch_list`` instead; this says so.
        """
        prefix = self._open(state_id, "b", owner).prefix
        files, markers = await asyncio.to_thread(list_batch, self.bucket, prefix)
        if not files and markers:
            raise UploadRefused(ALREADY_USED, "already_used")
        if not files:
            raise UploadRefused(
                "Nothing has arrived yet. If the user is still sending, wait for them to "
                "finish, then call again with the same upload_id."
            )
        if len(files) > 1 or files[0].members is not None:
            raise UploadRefused(
                f"The user sent {len(files)} files. Call file_batch_list with "
                f'batch="{state_id}", then file_upload with batch_file for each.'
            )
        file, data = await self.batch_read(state_id, owner, files[0].name)
        await self.batch_consume(state_id, owner, file)
        return {"page": Received(data, file.name, file.mime_type)}

    # --- batches -----------------------------------------------------------

    async def batch_files(self, batch: str, owner: str) -> List[BatchFile]:
        prefix = self._open(batch, "b", owner).prefix
        files, _ = await asyncio.to_thread(list_batch, self.bucket, prefix)
        return files

    async def batch_read(self, batch: str, owner: str, name: str) -> Tuple[BatchFile, bytes]:
        """The one file ``name``, from the bucket, not yet taken out of the batch."""
        prefix = self._open(batch, "b", owner).prefix

        def run() -> Tuple[BatchFile, bytes]:
            files, markers = list_batch(self.bucket, prefix)
            file = find(files, name, prefix, markers)
            return file, read_file(self.bucket, file)

        return await asyncio.to_thread(run)

    async def batch_consume(self, batch: str, owner: str, file: BatchFile) -> None:
        """Take a file that is in Odoo now out of the batch. Never fails the call:
        the write happened, and the lifecycle rule is behind a delete that did not."""
        prefix = self._open(batch, "b", owner).prefix
        try:
            gone = await asyncio.to_thread(consume, self.bucket, prefix, file)
        except BucketError:
            return
        for key in gone:
            self.ledger.release(key)

    def _exists(self, key: str) -> bool:
        try:
            b"".join(self.bucket.open_stream(key))
        except BucketError as e:
            if e.reason == "not_found":
                return False
            raise
        return True

    def _forget(self, keys: List[str]) -> None:
        for key in keys:
            try:
                self.bucket.delete(key)
            except BucketError:
                pass  # the lifecycle rule takes it within a day
            self.ledger.release(key)

    def seed(self, grant: Grant) -> None:
        """Count a batch's objects once per process (after a restart)."""
        if not self.ledger.seen(grant.prefix):
            objects = self.bucket.list_objects(grant.prefix)
            self.ledger.seed(grant.owner, grant.prefix, objects, grant.expires_at)


def upload_store(public_url: str, settings: Optional[S3Settings] = None):
    """The upload store for this deployment: the bucket when it is configured,
    else the in-memory store exactly as it always was."""
    if settings is None:
        return UploadStore(public_url)
    return S3UploadStore(public_url, settings)
