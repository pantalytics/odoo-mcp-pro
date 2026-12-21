# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""AWS Signature Version 4 for S3, by hand (ADR 0005, decision 7).

The package talks to an S3-compatible bucket and keeps httpx as its only HTTP
dependency, so this is the signing boto3 would do, in stdlib ``hmac``:

- ``presign``: query-string signing, the URL a browser or a client sends the
  bytes to without credentials of its own (PUT, UploadPart, GET, and the
  multipart calls the upload page makes).
- ``sign_headers``: header signing, for the calls this server makes itself
  (ranged GET, DELETE, ListObjectsV2, the multipart calls).

Both build on ``canonical_request`` / ``string_to_sign`` / ``signature``,
which are checked against AWS's published test suite. Addressing is
virtual-hosted style (``https://<bucket>.<endpoint>/<key>``), what Hetzner
documents and what the spike measured. S3 does not normalize paths, so a key
is encoded once, segment by segment, and never resolved.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union
from urllib.parse import quote, urlsplit

ALGORITHM = "AWS4-HMAC-SHA256"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
MAX_PRESIGN_SECONDS = 7 * 24 * 3600
"""SigV4's own ceiling on ``X-Amz-Expires``."""

Pairs = Sequence[Tuple[str, str]]
Headers = Union[Dict[str, str], Pairs]


def uri_encode(value: str, *, keep_slash: bool = False) -> str:
    """RFC 3986 encoding as SigV4 wants it: only ``A-Za-z0-9-._~`` stay.

    ``keep_slash`` keeps ``/`` (a key's path); a query name or value
    encodes it too.
    """
    return quote(value, safe="-_.~/" if keep_slash else "-_.~")


def canonical_query(query: Pairs) -> str:
    """Sorted by encoded name, then encoded value; ``name=`` for an empty value."""
    encoded = sorted((uri_encode(k), uri_encode(v)) for k, v in query)
    return "&".join(f"{k}={v}" for k, v in encoded)


def _header_pairs(headers: Headers) -> List[Tuple[str, str]]:
    return list(headers.items()) if isinstance(headers, dict) else list(headers)


def canonical_headers(headers: Headers) -> Tuple[str, str]:
    """(canonical header block, signed header list).

    Names lowercased and sorted, values trimmed with inner runs of spaces
    collapsed, a repeated header's values joined with commas in the order
    they came.
    """
    merged: Dict[str, List[str]] = {}
    for name, value in _header_pairs(headers):
        merged.setdefault(name.strip().lower(), []).append(" ".join(str(value).split()))
    names = sorted(merged)
    block = "".join(f"{n}:{','.join(merged[n])}\n" for n in names)
    return block, ";".join(names)


def canonical_request(
    method: str, path: str, query: Pairs, headers: Headers, payload_hash: str
) -> str:
    """The six lines SigV4 hashes. ``path`` is the raw path; it is encoded here."""
    block, signed = canonical_headers(headers)
    return "\n".join(
        [
            method.upper(),
            uri_encode(path or "/", keep_slash=True),
            canonical_query(query),
            block,
            signed,
            payload_hash,
        ]
    )


def scope(date: str, region: str, service: str) -> str:
    return f"{date}/{region}/{service}/aws4_request"


def string_to_sign(amz_date: str, credential_scope: str, creq: str) -> str:
    digest = hashlib.sha256(creq.encode("utf-8")).hexdigest()
    return f"{ALGORITHM}\n{amz_date}\n{credential_scope}\n{digest}"


def signing_key(secret_key: str, date: str, region: str, service: str) -> bytes:
    key = f"AWS4{secret_key}".encode("utf-8")
    for part in (date, region, service, "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    return key


def signature(secret_key: str, date: str, region: str, service: str, sts: str) -> str:
    key = signing_key(secret_key, date, region, service)
    return hmac.new(key, sts.encode("utf-8"), hashlib.sha256).hexdigest()


def amz_date(now: Optional[float] = None) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now))


@dataclass(frozen=True)
class S3Settings:
    """Where the bucket is and how to sign for it: all five, or no bucket."""

    endpoint: str
    region: str
    bucket: str
    access_key: str
    secret_key: str = field(repr=False)
    service: str = "s3"

    def __post_init__(self) -> None:
        parts = urlsplit(self.endpoint)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("ODOO_MCP_UPLOAD_S3_ENDPOINT must be an http(s) URL")
        if parts.path not in ("", "/") or parts.query:
            raise ValueError("ODOO_MCP_UPLOAD_S3_ENDPOINT must be the endpoint only, no path")
        for name in ("region", "bucket", "access_key", "secret_key"):
            if not getattr(self, name):
                raise ValueError(f"ODOO_MCP_UPLOAD_S3_{name.upper()} is empty")
        if "." in self.bucket or "/" in self.bucket:
            # A dot breaks the TLS name of a virtual-hosted bucket.
            raise ValueError("ODOO_MCP_UPLOAD_S3_BUCKET must be a name without dots or slashes")

    @property
    def host(self) -> str:
        """The bucket's virtual host, ``<bucket>.<endpoint host>[:port]``."""
        return f"{self.bucket}.{urlsplit(self.endpoint).netloc}"

    @property
    def origin(self) -> str:
        return f"{urlsplit(self.endpoint).scheme}://{self.host}"

    def url(self, key: str, query: Pairs = ()) -> str:
        """The object's URL, the query in canonical order."""
        path = "/" + uri_encode(key, keep_slash=True)
        qs = canonical_query(query)
        return f"{self.origin}{path}" + (f"?{qs}" if qs else "")


def presign(
    settings: S3Settings,
    method: str,
    key: str,
    *,
    query: Pairs = (),
    headers: Optional[Dict[str, str]] = None,
    expires: int = 3600,
    now: Optional[float] = None,
) -> str:
    """A URL that does ``method`` on ``key`` until ``expires`` seconds from now.

    ``headers`` are signed too and must then be sent exactly (``host`` is
    always signed; ``content-length`` binds a PUT to its size).
    """
    if not 1 <= expires <= MAX_PRESIGN_SECONDS:
        raise ValueError("expires must be between 1 second and 7 days")
    stamp = amz_date(now)
    cred_scope = scope(stamp[:8], settings.region, settings.service)
    signed_headers = {"host": settings.host, **{k.lower(): v for k, v in (headers or {}).items()}}
    _, signed_list = canonical_headers(signed_headers)
    params = list(query) + [
        ("X-Amz-Algorithm", ALGORITHM),
        ("X-Amz-Credential", f"{settings.access_key}/{cred_scope}"),
        ("X-Amz-Date", stamp),
        ("X-Amz-Expires", str(expires)),
        ("X-Amz-SignedHeaders", signed_list),
    ]
    creq = canonical_request(method, "/" + key, params, signed_headers, UNSIGNED_PAYLOAD)
    sig = signature(
        settings.secret_key,
        stamp[:8],
        settings.region,
        settings.service,
        string_to_sign(stamp, cred_scope, creq),
    )
    return settings.url(key, params + [("X-Amz-Signature", sig)])


def sign_headers(
    settings: S3Settings,
    method: str,
    key: str,
    *,
    query: Pairs = (),
    headers: Optional[Dict[str, str]] = None,
    body: bytes = b"",
    now: Optional[float] = None,
) -> Dict[str, str]:
    """The headers that authorize one request this server sends itself.

    The body is hashed into the signature (``x-amz-content-sha256``), so
    what S3 receives is what was signed. Returns every header to send,
    ``host`` included.
    """
    stamp = amz_date(now)
    cred_scope = scope(stamp[:8], settings.region, settings.service)
    payload = hashlib.sha256(body).hexdigest()
    out = {
        "host": settings.host,
        "x-amz-date": stamp,
        "x-amz-content-sha256": payload,
        **{k.lower(): v for k, v in (headers or {}).items()},
    }
    creq = canonical_request(method, "/" + key, list(query), out, payload)
    _, signed_list = canonical_headers(out)
    sig = signature(
        settings.secret_key,
        stamp[:8],
        settings.region,
        settings.service,
        string_to_sign(stamp, cred_scope, creq),
    )
    out["authorization"] = (
        f"{ALGORITHM} Credential={settings.access_key}/{cred_scope}, "
        f"SignedHeaders={signed_list}, Signature={sig}"
    )
    return out


def authorization(
    access_key: str,
    secret_key: str,
    region: str,
    service: str,
    method: str,
    path: str,
    query: Iterable[Tuple[str, str]],
    headers: Headers,
    payload_hash: str,
) -> str:
    """The ``Authorization`` value for a request whose headers carry ``x-amz-date``.

    The general form, for any service; the test suite's vectors run through it.
    """
    pairs = _header_pairs(headers)
    stamp = next(v for k, v in pairs if k.lower() == "x-amz-date")
    cred_scope = scope(stamp[:8], region, service)
    creq = canonical_request(method, path, list(query), pairs, payload_hash)
    _, signed_list = canonical_headers(pairs)
    sig = signature(secret_key, stamp[:8], region, service, string_to_sign(stamp, cred_scope, creq))
    return (
        f"{ALGORITHM} Credential={access_key}/{cred_scope}, "
        f"SignedHeaders={signed_list}, Signature={sig}"
    )
