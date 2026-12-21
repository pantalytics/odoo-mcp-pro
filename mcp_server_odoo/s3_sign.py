# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Where the upload bucket is (ADR 0005): ``S3Settings``.

The signing itself, SigV4 by hand in stdlib ``hmac``, lives in the shared
``odoo-open-file-upload`` library (``odoo_open_file_upload.sigv4`` and
``Bucket``), which odoo-open-migrate uses too. What stays here is this
package's settings: the five ``ODOO_MCP_UPLOAD_S3_*`` values, checked the way
they always were, and the ``Bucket`` they describe. The admin package imports
``S3Settings`` from this module by name.

Addressing is virtual-hosted (``https://<bucket>.<endpoint>/<key>``), what
Hetzner documents and what production runs on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from odoo_open_file_upload import Bucket


@dataclass(frozen=True)
class S3Settings:
    """Where the bucket is and how to sign for it: all five, or no bucket."""

    endpoint: str
    region: str
    bucket: str
    access_key: str
    secret_key: str = field(repr=False)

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
        """Where the browser sends the bytes (the upload page's CSP allows it)."""
        return f"{urlsplit(self.endpoint).scheme}://{self.host}"

    def open_bucket(self) -> Bucket:
        """The bucket, as the shared library talks to it."""
        return Bucket(
            self.endpoint.rstrip("/"),
            self.region,
            self.bucket,
            self.access_key,
            self.secret_key,
            path_style=False,
        )
