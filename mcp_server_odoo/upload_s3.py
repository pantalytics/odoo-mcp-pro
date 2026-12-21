# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Uploads into an S3-compatible bucket, the server only signing (ADR 0005).

``S3UploadStore`` answers the same calls ``uploads.UploadStore`` answers
(``ask``, ``ask_page``, ``take``, ``take_received``), so ``file_upload``
works with either, and adds batches: the upload page drops many files or a
zip into one key prefix, ``file_batch_list`` shows them, and ``file_upload`` /
``binary_field_set`` take them one at a time.

- The files extension's target is a presigned PUT, bound to the announced
  size (``content-length`` is signed). The retry reads the object back,
  checks it, writes it, deletes it.
- The upload page signs through ``/uploads/{token}/s3/`` (upload_s3_routes).
- Nothing about an upload lives in this process except the caps; the rest
  is the token and the bucket (upload_tokens).

Pick the store with ``upload_store(public_url, settings)``: with bucket
settings this one, without them the in-memory store, exactly as before.
"""

from __future__ import annotations

import asyncio
import math
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .downloads import sha256_digest
from .object_storage import ObjectStorageError, S3Client
from .s3_sign import S3Settings, presign
from .upload_batch_files import BatchFile, consume, find, list_batch, read_file
from .upload_tokens import (
    SignedBytes,
    batch_prefix,
    file_key,
    owner_id,
    parse_file_key,
    seal,
    token_secret,
    unseal,
)
from .uploads import (
    MAX_UPLOAD_BYTES,
    UPLOAD_PATH,
    UPLOAD_TTL_SECONDS,
    Received,
    UploadRefused,
    UploadStore,
    file_digest,
)

BATCH_TTL_SECONDS = 12 * 3600
"""How long a batch can be used: long enough to work through a thousand
files, inside the bucket's one-day lifecycle rule."""

MAX_BATCH_BYTES = 500 * 1024 * 1024
"""One batch: many files or one zip (ADR "Limits")."""

MAX_SIGNED_PER_OWNER = 2 * MAX_BATCH_BYTES
"""What one person may have signed for and not yet used."""

MAX_SIGNED_TOTAL = 20 * MAX_BATCH_BYTES
"""All of it at once, everybody together."""

PART_BYTES = 8 * 1024 * 1024
"""A multipart upload's part; the page uses the same size, so each part's
length is known here and signed into its URL. S3's minimum is 5 MiB."""

MAX_BATCH_FILES = 1000
"""Files one page takes per batch (a zip counts as one)."""


class S3UploadStore:
    """Upload states and batches in a bucket, behind signed tokens."""

    object_storage = True
    """What ``upload_route`` and the tools look at to tell the stores apart."""

    def __init__(
        self,
        public_url: str,
        settings: S3Settings,
        *,
        client: Optional[S3Client] = None,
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
        self.client = client or S3Client(settings)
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

    # --- tokens ------------------------------------------------------------

    def _new(self, kind: str, owner: str, **extra: Any) -> Dict[str, Any]:
        return {
            "k": kind,
            "o": owner_id(owner),
            "b": secrets.token_hex(12),
            "e": int(self._clock() + self.ttl_seconds),
            **extra,
        }

    def _open(self, token: str, kind: str, owner: Optional[str] = None) -> Dict[str, Any]:
        payload = unseal(self._secret, token, kind, self._clock())
        if owner is not None and payload["o"] != owner_id(owner):
            raise UploadRefused("This upload belongs to someone else")
        return payload

    def page_payload(self, token: str) -> Dict[str, Any]:
        """The batch a page token opens, for the signing routes. Raises when invalid."""
        return self._open(token, "b")

    def _url_expiry(self, payload: Dict[str, Any]) -> int:
        return max(1, min(UPLOAD_TTL_SECONDS, int(payload["e"] - self._clock())))

    # --- the files extension (UploadStore's calls) -------------------------

    def ask(self, owner: str, call: str, files: List[Dict[str, Any]]) -> Tuple[str, list]:
        """Presigned PUTs for ``files``. Returns (request_state, upload targets)."""
        entries = [[str(f["id"]), int(f["size"]), file_digest(f)] for f in files]
        payload = self._new("s", owner, c=call, f=entries)
        prefix = batch_prefix(payload)
        targets = []
        for (file_id, size, _), f in zip(entries, files, strict=True):
            if not 0 < size <= MAX_UPLOAD_BYTES:
                raise UploadRefused(f"File {file_id} must be 1 to {MAX_UPLOAD_BYTES} bytes")
            key = file_key(prefix, file_id, size, "file")
            refused = self.ledger.reserve(key, payload["o"], prefix, size, payload["e"])
            if refused:
                raise UploadRefused(refused[0].upper() + refused[1:])
            mime = f.get("mimeType") or "application/octet-stream"
            url = presign(
                self.settings,
                "PUT",
                key,
                headers={"content-length": str(size)},
                expires=min(UPLOAD_TTL_SECONDS, self.ttl_seconds),
                now=self._clock(),
            )
            targets.append(
                {
                    "fileId": file_id,
                    "url": url,
                    "headers": {"Content-Type": mime},
                    "credentials": "omit",
                }
            )
        return seal(self._secret, payload), targets

    def ask_page(self, owner: str, call: str) -> Tuple[str, str]:
        """A batch and the page its files are dropped on. Returns (batch, page URL).

        The batch id is also the page's token: the page signs only into its
        batch's prefix, and only its owner can use what lands there.
        """
        token = seal(self._secret, self._new("b", owner))
        return token, f"{self.public_url}{UPLOAD_PATH.format(token=token)}"

    async def take(self, state_id: str, owner: str, call: str) -> Dict[str, bytes]:
        payload = self._open(state_id, "s", owner)
        if payload.get("c") != call:
            raise UploadRefused("This upload belongs to another call")
        return await asyncio.to_thread(self._take_sync, payload)

    def _take_sync(self, payload: Dict[str, Any]) -> Dict[str, bytes]:
        prefix = batch_prefix(payload)
        files: Dict[str, bytes] = {}
        keys = []
        for file_id, size, _digest in payload["f"]:
            key = file_key(prefix, file_id, size, "file")
            data = self.client.get_if_exists(key)
            if data is None:
                raise UploadRefused(
                    "The file has not arrived yet, or was used already. If it is still "
                    "being sent, wait for it to finish, then call again with the same state."
                )
            keys.append(key)
            files[file_id] = data
        try:
            for file_id, size, digest in payload["f"]:
                if len(files[file_id]) != size:
                    raise UploadRefused(f"File {file_id} is not the size announced")
                if digest and sha256_digest(files[file_id]) != digest:
                    raise UploadRefused(f"File {file_id} does not match its digest")
        finally:
            self._forget(keys)
        return files

    async def take_received(self, state_id: str, owner: str, call: str) -> Dict[str, Received]:
        """The page's one file, for a ``file_upload`` called again with its ``upload_id``.

        A batch of more than one file (or a zip) is worked through with
        ``file_batch_list`` instead; this says so.
        """
        files = await self.batch_files(state_id, owner)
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
        prefix = batch_prefix(self._open(batch, "b", owner))
        files, _ = await asyncio.to_thread(list_batch, self.client, prefix)
        return files

    async def batch_read(self, batch: str, owner: str, name: str) -> Tuple[BatchFile, bytes]:
        """The one file ``name``, from the bucket, not yet taken out of the batch."""
        prefix = batch_prefix(self._open(batch, "b", owner))

        def run() -> Tuple[BatchFile, bytes]:
            files, _ = list_batch(self.client, prefix)
            file = find(files, name)
            return file, read_file(self.client, file)

        return await asyncio.to_thread(run)

    async def batch_consume(self, batch: str, owner: str, file: BatchFile) -> None:
        """Take a file that is in Odoo now out of the batch. Never fails the call:
        the write happened, and the lifecycle rule is behind a delete that did not."""
        prefix = batch_prefix(self._open(batch, "b", owner))
        try:
            gone = await asyncio.to_thread(consume, self.client, prefix, file)
        except ObjectStorageError:
            return
        for key in gone:
            self.ledger.release(key)

    def _forget(self, keys: List[str]) -> None:
        for key in keys:
            try:
                self.client.delete(key)
            except ObjectStorageError:
                pass  # the lifecycle rule takes it within a day
            self.ledger.release(key)

    # --- the upload page's signing calls -----------------------------------

    def seed(self, payload: Dict[str, Any]) -> None:
        """Count a batch's objects once per process (after a restart)."""
        prefix = batch_prefix(payload)
        if not self.ledger.seen(prefix):
            objects = [(o.key, o.size) for o in self.client.list(prefix)]
            self.ledger.seed(payload["o"], prefix, objects, payload["e"])

    def sign(self, payload: Dict[str, Any], action: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """A presigned URL for one call the page makes on the bucket.

        Every key is checked to sit under the batch's own prefix, and a new
        file is counted against the caps before anything is signed.
        """
        prefix = batch_prefix(payload)
        expires = self._url_expiry(payload)
        now = self._clock()
        if action in ("put", "create"):
            name = str(body.get("name") or body.get("key") or "")
            size = body.get("size")
            if not isinstance(size, int) or size <= 0:
                raise UploadRefused("Send the file's size")
            if size > self.max_batch_bytes:
                raise UploadRefused(f"That file is over {self.max_batch_bytes // 1048576} MB")
            if size > MAX_UPLOAD_BYTES and not name.lower().endswith(".zip"):
                raise UploadRefused(
                    f"That file is over {MAX_UPLOAD_BYTES // 1048576} MB; only a zip may be larger"
                )
            key = file_key(prefix, str(body.get("key") or name), size, name)
            refused = self.ledger.reserve(key, payload["o"], prefix, size, payload["e"])
            if refused:
                raise UploadRefused(refused[0].upper() + refused[1:])
            if action == "put":
                headers = {"content-length": str(size)}
                url = presign(self.settings, "PUT", key, headers=headers, expires=expires, now=now)
            else:
                url = presign(
                    self.settings, "POST", key, query=(("uploads", ""),), expires=expires, now=now
                )
            return {"url": url, "key": key}
        key = str(body.get("key") or "")
        parsed = parse_file_key(prefix, key)
        if parsed is None:
            raise UploadRefused("That key is not part of this upload")
        size = parsed[0]
        upload_id = str(body.get("uploadId") or "")
        if action == "delete":
            self.ledger.release(key)
            return {"url": presign(self.settings, "DELETE", key, expires=expires, now=now)}
        if not upload_id:
            raise UploadRefused("Send the multipart upload's id")
        query: Tuple[Tuple[str, str], ...] = (("uploadId", upload_id),)
        if action == "part":
            number = body.get("partNumber")
            parts = math.ceil(size / PART_BYTES)
            if not isinstance(number, int) or not 1 <= number <= parts:
                raise UploadRefused(f"A part number from 1 to {parts}")
            length = min(PART_BYTES, size - (number - 1) * PART_BYTES)
            url = presign(
                self.settings,
                "PUT",
                key,
                query=(("partNumber", str(number)),) + query,
                headers={"content-length": str(length)},
                expires=expires,
                now=now,
            )
        elif action == "complete":
            url = presign(self.settings, "POST", key, query=query, expires=expires, now=now)
        elif action == "parts":
            url = presign(self.settings, "GET", key, query=query, expires=expires, now=now)
        elif action == "abort":
            self.ledger.release(key)
            url = presign(self.settings, "DELETE", key, query=query, expires=expires, now=now)
        else:
            raise UploadRefused(f"Unknown action {action!r}")
        return {"url": url}


def upload_store(public_url: str, settings: Optional[S3Settings] = None):
    """The upload store for this deployment: the bucket when it is configured,
    else the in-memory store exactly as it always was."""
    if settings is None:
        return UploadStore(public_url)
    return S3UploadStore(public_url, settings)
