"""A bucket in a dict, behind httpx.MockTransport, that checks every signature.

Enough S3 for the upload store: objects (PUT, GET with Range, HEAD, DELETE),
ListObjectsV2 with paging, and multipart (create, part, list parts,
complete, abort). Each request's SigV4 signature is recomputed from what
arrived, query-string or header, and a wrong or expired one is a 403 like
S3's. It uses the package's own canonicalization, so it proves the URL a
presign produces survives the trip and the signed headers are sent; the
canonicalization itself is pinned by AWS's vectors in test_s3_sign.py.
"""

from __future__ import annotations

import calendar
import hashlib
import re
import time
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx

from mcp_server_odoo import s3_sign
from mcp_server_odoo.s3_sign import S3Settings

SETTINGS = S3Settings(
    endpoint="https://fsn1.example-objectstorage.com",
    region="fsn1",
    bucket="uploads-test",
    access_key="AKIDTEST",
    secret_key="secret/test+key",
)


def _parse_stamp(stamp: str) -> float:
    return calendar.timegm(time.strptime(stamp, "%Y%m%dT%H%M%SZ"))


class FakeS3:
    def __init__(self, settings: S3Settings = SETTINGS, *, page_size: int = 1000, clock=time.time):
        self.settings = settings
        self.objects: Dict[str, bytes] = {}
        self.uploads: Dict[str, Tuple[str, Dict[int, bytes]]] = {}
        self.page_size = page_size
        self.clock = clock
        self.requests: List[Tuple[str, str, Optional[str], Optional[str]]] = []
        self.transport = httpx.MockTransport(self.handle)

    # --- signatures --------------------------------------------------------

    def _verify(self, request: httpx.Request, pairs: List[Tuple[str, str]], key: str) -> bool:
        params = dict(pairs)
        if "X-Amz-Signature" in params:
            signed = params["X-Amz-SignedHeaders"].split(";")
            stamp = params["X-Amz-Date"]
            if _parse_stamp(stamp) + int(params["X-Amz-Expires"]) < self.clock():
                return False
            query = [(k, v) for k, v in pairs if k != "X-Amz-Signature"]
            payload = s3_sign.UNSIGNED_PAYLOAD
            given = params["X-Amz-Signature"]
        else:
            auth = request.headers.get("authorization", "")
            m = re.match(r".*SignedHeaders=([^,]+), Signature=([0-9a-f]+)$", auth)
            if not m:
                return False
            signed, given = m.group(1).split(";"), m.group(2)
            stamp = request.headers["x-amz-date"]
            query = pairs
            payload = request.headers["x-amz-content-sha256"]
            if payload != hashlib.sha256(request.content).hexdigest():
                return False
        headers = [(h, request.headers.get(h, "")) for h in signed]
        creq = s3_sign.canonical_request(request.method, "/" + key, query, headers, payload)
        scope = s3_sign.scope(stamp[:8], self.settings.region, "s3")
        sts = s3_sign.string_to_sign(stamp, scope, creq)
        want = s3_sign.signature(
            self.settings.secret_key, stamp[:8], self.settings.region, "s3", sts
        )
        return given == want

    # --- requests ----------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        assert url.hostname == self.settings.host.split(":")[0], url.hostname
        key = unquote(url.path[1:])
        pairs = parse_qsl(url.query, keep_blank_values=True)
        q = dict(pairs)
        self.requests.append(
            (request.method, key, q.get("partNumber"), request.headers.get("range"))
        )
        if not self._verify(request, pairs, key):
            return self._error(403, "SignatureDoesNotMatch")
        body = request.content
        if request.method == "PUT" and "uploadId" in q:
            if q["uploadId"] not in self.uploads:
                return self._error(404, "NoSuchUpload")
            self.uploads[q["uploadId"]][1][int(q["partNumber"])] = body
            return httpx.Response(200, headers={"etag": f'"{hashlib.md5(body).hexdigest()}"'})
        if request.method == "PUT":
            self.objects[key] = body
            return httpx.Response(200, headers={"etag": '"x"'})
        if request.method == "POST" and "uploads" in q:
            upload_id = f"up{len(self.uploads) + 1}"
            self.uploads[upload_id] = (key, {})
            xml = f"<InitiateMultipartUploadResult><UploadId>{upload_id}</UploadId></InitiateMultipartUploadResult>"
            return httpx.Response(200, content=xml.encode())
        if request.method == "POST" and "uploadId" in q:
            _, parts = self.uploads.pop(q["uploadId"])
            numbers = [int(p.text) for p in ET.fromstring(body).iter("PartNumber")]
            self.objects[key] = b"".join(parts[n] for n in numbers)
            xml = (
                '<CompleteMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<Location>{self.settings.origin}/{key}</Location><Bucket>{self.settings.bucket}"
                f'</Bucket><Key>{key}</Key><ETag>"m-{len(numbers)}"</ETag>'
                "</CompleteMultipartUploadResult>"
            )
            return httpx.Response(200, content=xml.encode())
        if request.method == "DELETE" and "uploadId" in q:
            self.uploads.pop(q["uploadId"], None)
            return httpx.Response(204)
        if request.method == "DELETE":
            self.objects.pop(key, None)
            return httpx.Response(204)
        if request.method == "GET" and q.get("list-type") == "2":
            return self._list(q.get("prefix", ""), q.get("continuation-token"))
        if request.method == "GET" and "uploadId" in q:
            _, parts = self.uploads[q["uploadId"]]
            xml = "".join(
                f"<Part><PartNumber>{n}</PartNumber><ETag>e{n}</ETag></Part>" for n in sorted(parts)
            )
            return httpx.Response(200, content=f"<ListPartsResult>{xml}</ListPartsResult>".encode())
        data = self.objects.get(key)
        if data is None:
            return self._error(404, "NoSuchKey")
        if request.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(data))})
        rng = request.headers.get("range")
        if rng:
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", rng)
            start, end = int(m.group(1)), int(m.group(2) or len(data) - 1)
            return httpx.Response(206, content=data[start : end + 1])
        return httpx.Response(200, content=data)

    def _list(self, prefix: str, token: Optional[str]) -> httpx.Response:
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        start = int(token or 0)
        page = keys[start : start + self.page_size]
        more = start + self.page_size < len(keys)
        items = "".join(
            f"<Contents><Key>{k}</Key><Size>{len(self.objects[k])}</Size></Contents>" for k in page
        )
        tail = (
            f"<NextContinuationToken>{start + self.page_size}</NextContinuationToken>"
            if more
            else ""
        )
        xml = (
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>{items}{tail}</ListBucketResult>"
        )
        return httpx.Response(200, content=xml.encode())

    @staticmethod
    def _error(status: int, code: str) -> httpx.Response:
        return httpx.Response(status, content=f"<Error><Code>{code}</Code></Error>".encode())

    # --- what a browser does with a presigned URL ---------------------------

    def send(self, method: str, url: str, body: bytes = b"", headers=None) -> httpx.Response:
        with httpx.Client(transport=self.transport) as client:
            return client.request(method, url, content=body, headers=headers or {})
