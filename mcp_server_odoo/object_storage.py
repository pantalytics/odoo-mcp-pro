# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""The calls this server makes to the upload bucket itself (ADR 0005).

Bytes from a browser or a client go to the bucket on a presigned URL and
never pass through here; what is left for the server is reading back the
one file a tool writes into Odoo (a zip member by range), listing a batch,
deleting what was used, and the multipart bookkeeping. Every request is
signed with ``s3_sign.sign_headers``; the client is plain httpx, sync,
because the zip reader (``RangedObject``) hands it to ``zipfile``, which
reads synchronously. Async callers run it in a thread.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple

import httpx

from .s3_sign import S3Settings, sign_headers

TIMEOUT_SECONDS = 60.0
_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


class ObjectStorageError(Exception):
    """The bucket refused a call, or answered something unreadable."""


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int


def _find(node: ET.Element, name: str) -> Optional[ET.Element]:
    found = node.find(_NS + name)
    return found if found is not None else node.find(name)


def _text(node: ET.Element, name: str) -> str:
    found = _find(node, name)
    return (found.text or "") if found is not None else ""


def _all(node: ET.Element, name: str) -> List[ET.Element]:
    return node.findall(_NS + name) or node.findall(name)


class S3Client:
    """Signed requests to one bucket. ``transport`` is for tests."""

    def __init__(
        self,
        settings: S3Settings,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        timeout: float = TIMEOUT_SECONDS,
    ):
        self.settings = settings
        self._http = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    def _send(
        self,
        method: str,
        key: str,
        *,
        query: Tuple[Tuple[str, str], ...] = (),
        headers: Optional[Dict[str, str]] = None,
        body: bytes = b"",
        ok: Tuple[int, ...] = (200,),
    ) -> httpx.Response:
        signed = sign_headers(self.settings, method, key, query=query, headers=headers, body=body)
        signed.pop("host")  # httpx sets it from the URL, the same value
        url = self.settings.url(key, query)
        response = self._http.request(method, url, headers=signed, content=body or None)
        if response.status_code not in ok:
            code = ""
            try:
                code = _text(ET.fromstring(response.content), "Code")
            except ET.ParseError:
                pass
            raise ObjectStorageError(
                f"{method} on the upload bucket answered {response.status_code}"
                + (f" {code}" if code else "")
            )
        return response

    # --- objects -----------------------------------------------------------

    def head(self, key: str) -> Optional[int]:
        """The object's size, or None when there is no such object."""
        response = self._send("HEAD", key, ok=(200, 404))
        if response.status_code == 404:
            return None
        return int(response.headers.get("content-length", "0"))

    def get(self, key: str, *, start: Optional[int] = None, end: Optional[int] = None) -> bytes:
        """The object, or bytes ``start``..``end`` of it (inclusive) as a 206."""
        if start is None:
            return self._send("GET", key).content
        rng = f"bytes={start}-" + ("" if end is None else str(end))
        return self._send("GET", key, headers={"range": rng}, ok=(206,)).content

    def get_if_exists(self, key: str) -> Optional[bytes]:
        response = self._send("GET", key, ok=(200, 404))
        return None if response.status_code == 404 else response.content

    def put(self, key: str, body: bytes, content_type: str = "application/octet-stream") -> None:
        self._send("PUT", key, headers={"content-type": content_type}, body=body)

    def delete(self, key: str) -> None:
        """Gone afterwards; S3 answers 204 for a key that was never there too."""
        self._send("DELETE", key, ok=(200, 204))

    def list(self, prefix: str) -> List[StoredObject]:
        """Every object under ``prefix`` (ListObjectsV2, all pages)."""
        return list(self._iter_list(prefix))

    def _iter_list(self, prefix: str) -> Iterator[StoredObject]:
        token: Optional[str] = None
        while True:
            query: List[Tuple[str, str]] = [("list-type", "2"), ("prefix", prefix)]
            if token:
                query.append(("continuation-token", token))
            root = ET.fromstring(self._send("GET", "", query=tuple(query)).content)
            for item in _all(root, "Contents"):
                yield StoredObject(_text(item, "Key"), int(_text(item, "Size") or 0))
            token = _text(root, "NextContinuationToken")
            if _text(root, "IsTruncated") != "true" or not token:
                return

    # --- multipart ---------------------------------------------------------

    def create_multipart(self, key: str, content_type: str = "application/octet-stream") -> str:
        response = self._send(
            "POST", key, query=(("uploads", ""),), headers={"content-type": content_type}
        )
        upload_id = _text(ET.fromstring(response.content), "UploadId")
        if not upload_id:
            raise ObjectStorageError("The bucket started a multipart upload without an id")
        return upload_id

    def list_parts(self, key: str, upload_id: str) -> List[Tuple[int, str]]:
        response = self._send("GET", key, query=(("uploadId", upload_id),))
        root = ET.fromstring(response.content)
        return [(int(_text(p, "PartNumber")), _text(p, "ETag")) for p in _all(root, "Part")]

    def complete_multipart(self, key: str, upload_id: str, parts: List[Tuple[int, str]]) -> None:
        body = "<CompleteMultipartUpload>" + "".join(
            f"<Part><PartNumber>{n}</PartNumber><ETag>{_xml_escape(etag)}</ETag></Part>"
            for n, etag in sorted(parts)
        )
        body += "</CompleteMultipartUpload>"
        response = self._send(
            "POST",
            key,
            query=(("uploadId", upload_id),),
            headers={"content-type": "application/xml"},
            body=body.encode(),
        )
        # S3 can answer 200 with an error document once the parts are joined.
        if _find(ET.fromstring(response.content), "Code") is not None:
            raise ObjectStorageError("The bucket could not join the uploaded parts")

    def abort_multipart(self, key: str, upload_id: str) -> None:
        self._send("DELETE", key, query=(("uploadId", upload_id),), ok=(200, 204, 404))


def _xml_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class RangedObject(io.RawIOBase):
    """A bucket object as a seekable file, read by ranged GETs.

    What ``zipfile`` needs to read a zip's central directory and one member
    without the rest of the archive: it seeks to the end, reads the last few
    kilobytes, then the directory, then the one member. Reads are buffered in
    ``block`` sized pieces so its small reads cost one request, not hundreds.
    """

    def __init__(self, client: S3Client, key: str, size: int, *, block: int = 256 * 1024):
        self._client = client
        self._key = key
        self._size = size
        self._pos = 0
        self._block = block
        self._buf_start = 0
        self._buf = b""
        self.requests = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = self._size - self._pos
        n = min(n, self._size - self._pos)
        if n <= 0:
            return b""
        offset = self._pos - self._buf_start
        if not (0 <= offset and offset + n <= len(self._buf)):
            want = max(n, self._block)
            # Near the end, take the whole tail: the end record, a zip64
            # locator and usually the directory come back in one request.
            start = max(0, min(self._pos, self._size - want))
            end = min(start + want, self._size) - 1
            self._buf = self._client.get(self._key, start=start, end=end)
            self._buf_start = start
            self.requests += 1
            offset = self._pos - start
            if len(self._buf) < offset + n:
                raise ObjectStorageError("The bucket returned fewer bytes than asked for")
        data = self._buf[offset : offset + n]
        self._pos += len(data)
        return data

    def readinto(self, b) -> int:  # type: ignore[override]
        data = self.read(len(b))
        b[: len(data)] = data
        return len(data)
