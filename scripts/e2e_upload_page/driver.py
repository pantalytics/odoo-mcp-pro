"""The Uppy upload page in a real browser, against a local signature-checking bucket.

Drops a PDF, a 21 MB zip (three multipart parts) and a 26 MB video (refused
in the page) on the page, then lists the batch and reads one zip member by
range. Needs uvicorn and node with playwright (npm i -g playwright; npx
playwright install chromium). Chromium resolves *.localhost to loopback,
which gives the bucket a virtual-hosted origin of its own.

    python scripts/e2e_upload_page/driver.py
"""

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from mcp_server_odoo.object_storage import S3Client  # noqa: E402
from mcp_server_odoo.s3_sign import S3Settings  # noqa: E402
from mcp_server_odoo.upload_s3 import S3UploadStore  # noqa: E402
from mcp_server_odoo.uploads import upload_route  # noqa: E402
from tests.helpers.fake_s3 import FakeS3  # noqa: E402

SETTINGS = S3Settings(
    "http://localhost:8766", "fsn1", "uploads-test", "AKIDTEST", "secret/test+key"
)

fake = FakeS3(SETTINGS)
store = S3UploadStore(
    "http://127.0.0.1:8765", SETTINGS, client=S3Client(SETTINGS, transport=fake.transport)
)
batch, page = store.ask_page("alice", "call")

CORS = {
    "access-control-allow-origin": "http://127.0.0.1:8765",
    "access-control-allow-methods": "PUT,GET,POST,DELETE",
    "access-control-allow-headers": "*",
    "access-control-expose-headers": "ETag",
}


async def bucket(request: Request):
    if request.method == "OPTIONS":
        return Response("", 200, headers=CORS)
    url = str(request.url)
    headers = {
        k: v for k, v in request.headers.items() if k.lower() not in ("host", "origin", "referer")
    }
    body = await request.body()
    req = httpx.Request(request.method, url, headers=headers, content=body)
    resp = fake.handle(req)
    if resp.status_code >= 300:
        print("BUCKET", request.method, resp.status_code, resp.content[:80], flush=True)
    return Response(
        resp.content,
        resp.status_code,
        headers={
            **CORS,
            **{k: v for k, v in resp.headers.items() if k.lower() in ("etag", "content-type")},
        },
    )


app = Starlette(routes=[upload_route(store)])
bucket_app = Starlette(
    routes=[Route("/{p:path}", bucket, methods=["GET", "PUT", "POST", "DELETE", "HEAD", "OPTIONS"])]
)
bs = uvicorn.Server(uvicorn.Config(bucket_app, host="127.0.0.1", port=8766, log_level="warning"))
threading.Thread(target=bs.run, daemon=True).start()
server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8765, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
time.sleep(1.5)

work = Path(tempfile.mkdtemp())
os.chdir(work)
os.makedirs("files", exist_ok=True)
open("files/bon.pdf", "wb").write(b"%PDF-1.7 " + os.urandom(3000))
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
    for i in range(3):
        z.writestr(f"photos/SKU-{i}.jpg", os.urandom(7 * 1024 * 1024))
open("files/photos.zip", "wb").write(buf.getvalue())
open("files/huge.mov", "wb").write(b"\0" * (26 * 1024 * 1024))

r = subprocess.run(
    ["node", str(HERE / "browser.js"), page, SETTINGS.origin],
    capture_output=True,
    text=True,
    timeout=180,
    env={**os.environ, "NODE_PATH": os.environ.get("NODE_PATH", "/opt/node22/lib/node_modules")},
)
print(r.stdout[-3000:], r.stderr[-3000:])
files = asyncio.run(store.batch_files(batch, "alice"))
print("BATCH:", [(f.name, f.size) for f in files])
parts = sum(1 for q in fake.requests if q[2])
print("PARTS:", parts)
_, data = asyncio.run(store.batch_read(batch, "alice", "photos.zip/photos/SKU-1.jpg"))
ok = {f.name for f in files} == {
    "bon.pdf",
    "photos.zip",
    *(f"photos.zip/photos/SKU-{i}.jpg" for i in range(3)),
}
ok = (
    ok and "Done." in r.stdout and len(data) == 7 * 1024 * 1024 and parts == 3 and r.returncode == 0
)
print("E2E", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
