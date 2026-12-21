"""Can a browser upload large files straight into an S3 bucket we only sign for?

Every claim the upload design leans on, checked against a real bucket. Exits
non-zero on the first claim that fails. Imported by nothing.

    S3_ENDPOINT=https://fsn1.your-objectstorage.com S3_REGION=fsn1 \
    S3_BUCKET=... S3_ACCESS_KEY=... S3_SECRET_KEY=... python spike.py

Writes only under spike/<random>/ and removes what it wrote. Sets CORS and a
lifecycle rule on the bucket, so point it at a bucket made for uploads.
"""

import hashlib
import io
import os
import secrets
import sys
import time
import zipfile

import boto3
import httpx
from botocore.config import Config

# The origin the upload page is served from: the bucket's CORS rule allows it
# alone. One bucket per environment, so one origin per bucket.
ORIGIN = os.environ.get("S3_ORIGIN", "").strip() or sys.exit(
    "Set S3_ORIGIN, e.g. https://mcp.pantalytics.com."
)
PART = 5 * 1024 * 1024  # S3's smallest part, the last excepted


def env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Set {name}.")
    return value


def check(claim, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {claim}" + (f"  ({detail})" if detail else ""))
    if not ok:
        sys.exit(1)


def main():
    bucket = env("S3_BUCKET")
    s3 = boto3.client(
        "s3",
        endpoint_url=env("S3_ENDPOINT"),
        region_name=env("S3_REGION"),
        aws_access_key_id=env("S3_ACCESS_KEY"),
        aws_secret_access_key=env("S3_SECRET_KEY"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    prefix = f"spike/{secrets.token_hex(6)}/"
    http = httpx.Client(timeout=120)
    written = []
    try:
        # 1. One presigned PUT, sent by a plain HTTP client as a browser would.
        key = prefix + "one.pdf"
        body = b"%PDF-1.4 " + os.urandom(1024)
        url = s3.generate_presigned_url(
            "put_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=3600
        )
        r = http.put(url, content=body)
        written.append(key)
        check("presigned PUT from a plain client", r.status_code == 200, r.status_code)
        got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        check("the object holds exactly what was sent", got == body)

        # 1b. The package's own signer (stdlib SigV4, ADR decision 7): a PUT
        # bound to its size by a signed content-length, the wrong size refused,
        # and the server-side calls (ranged GET, list, delete) with signed headers.
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        from mcp_server_odoo.object_storage import S3Client
        from mcp_server_odoo.s3_sign import S3Settings, presign

        ours = S3Settings(
            env("S3_ENDPOINT"), env("S3_REGION"), bucket, env("S3_ACCESS_KEY"), env("S3_SECRET_KEY")
        )
        key = prefix + "ours.bin"
        signed = presign(ours, "PUT", key, headers={"content-length": str(len(body))})
        check(
            "our presign, wrong size refused",
            http.put(signed, content=body + b"x").status_code == 403,
        )
        r = http.put(signed, content=body)
        written.append(key)
        check("our presigned PUT with signed content-length", r.status_code == 200, r.status_code)
        client = S3Client(ours)
        check("our ranged GET", client.get(key, start=0, end=3) == body[:4])
        check(
            "our ListObjectsV2", [o.key for o in client.list(prefix)] == [prefix + "one.pdf", key]
        )
        client.delete(key)
        check("our DELETE", client.head(key) is None)

        # 2. Multipart, every part through its own presigned URL.
        key = prefix + "big.zip"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for i in range(3):
                z.writestr(f"photo_{i}.jpg", os.urandom(4 * 1024 * 1024))
        blob = buf.getvalue()
        up = s3.create_multipart_upload(Bucket=bucket, Key=key)["UploadId"]
        parts = []
        for n, start in enumerate(range(0, len(blob), PART), start=1):
            purl = s3.generate_presigned_url(
                "upload_part",
                Params={"Bucket": bucket, "Key": key, "UploadId": up, "PartNumber": n},
                ExpiresIn=3600,
            )
            r = http.put(purl, content=blob[start : start + PART])
            check(f"presigned part {n} accepted", r.status_code == 200, r.status_code)
            parts.append({"PartNumber": n, "ETag": r.headers["etag"]})
        s3.complete_multipart_upload(
            Bucket=bucket, Key=key, UploadId=up, MultipartUpload={"Parts": parts}
        )
        written.append(key)
        got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        check(
            "multipart object matches, byte for byte",
            hashlib.sha256(got).digest() == hashlib.sha256(blob).digest(),
            f"{len(parts)} parts, {len(blob)} bytes",
        )

        # 3. A ranged GET: what reading a zip's directory without the whole file needs.
        r = http.get(
            s3.generate_presigned_url(
                "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=600
            ),
            headers={"Range": "bytes=-22"},
        )
        check(
            "ranged GET answers 206 with the zip's tail",
            r.status_code == 206 and r.content[:4] == b"PK\x05\x06",
            r.status_code,
        )

        # 4. An expired link is refused.
        short = s3.generate_presigned_url(
            "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=1
        )
        time.sleep(3)
        r = http.get(short)
        check("an expired link is refused", r.status_code in (400, 403), r.status_code)

        # 5. CORS, so the upload page on our origin may PUT straight to the bucket.
        s3.put_bucket_cors(
            Bucket=bucket,
            CORSConfiguration={
                "CORSRules": [
                    {
                        "AllowedOrigins": [ORIGIN],
                        "AllowedMethods": ["PUT", "GET"],
                        "AllowedHeaders": ["*"],
                        "ExposeHeaders": ["ETag"],
                        "MaxAgeSeconds": 3600,
                    }
                ]
            },
        )
        r = http.request(
            "OPTIONS",
            url,
            headers={
                "Origin": ORIGIN,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        allowed = r.headers.get("access-control-allow-origin")
        check(
            "CORS preflight allows our origin",
            allowed in (ORIGIN, "*"),
            f"{r.status_code} {allowed}",
        )
        exposed = (r.headers.get("access-control-expose-headers") or "").lower()
        print(
            f"info  ETag exposed on preflight: {'etag' in exposed} (checked again on a real browser PUT)"
        )

        # 6. A lifecycle rule as the safety net behind our own delete.
        s3.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "uploads-expire",
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "Expiration": {"Days": 1},
                        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
                    }
                ]
            },
        )
        rules = s3.get_bucket_lifecycle_configuration(Bucket=bucket)["Rules"]
        check(
            "lifecycle rule stored (expire and abort after a day)",
            any(x["ID"] == "uploads-expire" for x in rules),
        )
    finally:
        for key in written:
            s3.delete_object(Bucket=bucket, Key=key)
        print(f"cleaned up {len(written)} objects under {prefix}")


if __name__ == "__main__":
    main()
