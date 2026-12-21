"""A bucket in a dict that checks every signature, for the shared library's ``Bucket``.

Enough S3 for the upload store: objects (PUT, GET with Range, HEAD, DELETE),
ListObjectsV2 with paging, and multipart (create, part, list parts,
complete, abort). Each request's SigV4 signature is recomputed from what
arrived, query-string or header, with ``odoo_open_file_upload.sigv4``, and a
wrong or expired one is a 403 like S3's. That proves a presigned URL survives
the trip and its signed headers (a PUT's ``content-length``) are sent; the
canonicalization itself is pinned by AWS's vectors in the library's tests.

Two ways in: ``fake.bucket()`` is a ``Bucket`` whose server-side requests
land here (a urllib handler), and ``fake.send`` / ``fake.transport`` are what
a browser does with a presigned URL.
"""

from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import io
import re
import time
import urllib.error
import urllib.request
import urllib.response
import xml.etree.ElementTree as ET
from email.message import Message
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
from odoo_open_file_upload import Bucket, sigv4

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


class _Handler(urllib.request.BaseHandler):
    """Hands every urllib request to the fake instead of the network."""

    handler_order = 100

    def __init__(self, fake: "FakeS3"):
        self.fake = fake

    def _open(self, req: urllib.request.Request):
        headers = dict(req.header_items())
        request = httpx.Request(req.get_method(), req.full_url, headers=headers, content=req.data)
        resp = self.fake.handle(request)
        msg = Message()
        for k, v in resp.headers.items():
            msg[k] = v
        if "content-length" not in resp.headers:
            msg["content-length"] = str(len(resp.content))
        out = urllib.response.addinfourl(
            io.BytesIO(resp.content), msg, req.full_url, resp.status_code
        )
        out.msg = "OK"
        if resp.status_code >= 300:
            raise urllib.error.HTTPError(
                req.full_url, resp.status_code, "", msg, io.BytesIO(resp.content)
            )
        return out

    http_open = _open
    https_open = _open


class FakeS3:
    def __init__(self, settings: S3Settings = SETTINGS, *, page_size: int = 1000, clock=time.time):
        self.settings = settings
        self.creds = sigv4.Credentials(settings.access_key, settings.secret_key, settings.region)
        self.objects: Dict[str, bytes] = {}
        self.uploads: Dict[str, Tuple[str, Dict[int, bytes]]] = {}
        self.page_size = page_size
        self.clock = clock
        self.requests: List[Tuple[str, str, Optional[str], Optional[str]]] = []
        self.transport = httpx.MockTransport(self.handle)

    def bucket(self) -> Bucket:
        """The store's ``Bucket``, its requests answered here."""
        bucket = self.settings.open_bucket()
        bucket._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _Handler(self)
        )
        return bucket

    # --- signatures --------------------------------------------------------

    def _verify(self, request: httpx.Request, pairs: List[Tuple[str, str]], key: str) -> bool:
        params = dict(pairs)
        url = urlsplit(str(request.url))
        base = f"{url.scheme}://{url.netloc}{url.path}"
        if "X-Amz-Signature" in params:
            stamp = params["X-Amz-Date"]
            if _parse_stamp(stamp) + int(params["X-Amz-Expires"]) < self.clock():
                return False
            signed = [h for h in params["X-Amz-SignedHeaders"].split(";") if h != "host"]
            query = {k: v for k, v in pairs if not k.startswith("X-Amz-")}
            again = sigv4.presign(
                self.creds,
                request.method,
                base,
                expires=int(params["X-Amz-Expires"]),
                query=query,
                headers={h: request.headers.get(h, "") for h in signed},
                now=dt.datetime.fromtimestamp(_parse_stamp(stamp), dt.timezone.utc),
            )
            return (
                dict(parse_qsl(urlsplit(again).query))["X-Amz-Signature"]
                == params["X-Amz-Signature"]
            )
        auth = request.headers.get("authorization", "")
        m = re.match(r".*SignedHeaders=([^,]+), Signature=([0-9a-f]+)$", auth)
        if not m:
            return False
        payload = request.headers.get("x-amz-content-sha256", "")
        if payload != hashlib.sha256(request.content).hexdigest():
            return False
        signed = [h for h in m.group(1).split(";") if h != "host"]
        again = sigv4.sign_headers(
            self.creds,
            request.method,
            base,
            query=dict(pairs),
            headers={h: request.headers.get(h, "") for h in signed},
            payload_sha256=payload,
        )
        return again["authorization"] == auth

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
                f"<Part><PartNumber>{n}</PartNumber><ETag>e{n}</ETag><Size>{len(parts[n])}</Size></Part>"
                for n in sorted(parts)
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
