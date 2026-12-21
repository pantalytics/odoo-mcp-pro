"""The upload page in a real browser, against a local S3 server (moto).

Drops a PDF, a 21 MB zip (over the multipart threshold, so it goes up in
parts) and a 26 MB video on the page: the first two must arrive, the video
must be refused in the page, and the signer must refuse it too when asked
directly. Then the batch is listed and one zip member read by range. moto
checks no signatures; the signature-checking fake in tests/helpers does.

Needs moto (``pip install "moto[server]"``), uvicorn, and node with
playwright (``npm i -g playwright``). ``CHROMIUM`` points at a browser of
your own (with ``--no-sandbox`` where the sandbox is unavailable):

    CHROMIUM=/opt/pw-browsers/chromium python scripts/e2e_upload_page/driver.py
"""

import asyncio
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import uvicorn
from starlette.applications import Starlette

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from odoo_open_file_upload import Bucket  # noqa: E402

from mcp_server_odoo.s3_sign import S3Settings  # noqa: E402
from mcp_server_odoo.upload_s3 import S3UploadStore  # noqa: E402
from mcp_server_odoo.uploads import upload_route  # noqa: E402

os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
MiB = 1024 * 1024


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


bucket_port, page_port = free_port(), free_port()
moto = subprocess.Popen(
    [
        shutil.which("moto_server", path=str(Path(sys.executable).parent)) or "moto_server",
        "-H",
        "127.0.0.1",
        "-p",
        str(bucket_port),
    ],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
endpoint = f"http://127.0.0.1:{bucket_port}"
plain = urllib.request.build_opener(urllib.request.ProxyHandler({}))
for _ in range(100):
    try:
        plain.open(endpoint + "/", timeout=1).close()
        break
    except OSError:
        time.sleep(0.2)
plain.open(urllib.request.Request(endpoint + "/uploads-test", method="PUT")).close()

origin = f"http://127.0.0.1:{page_port}"
settings = S3Settings(endpoint, "us-east-1", "uploads-test", "AKIDTEST", "secret/test+key")
# moto answers path-style on 127.0.0.1; production is virtual-hosted (S3Settings).
bucket = Bucket(endpoint, "us-east-1", "uploads-test", "AKIDTEST", "secret/test+key")
bucket.ensure_rules([origin])
store = S3UploadStore(origin, settings, bucket=bucket)
batch, page = store.ask_page("alice", "call")

server = uvicorn.Server(
    uvicorn.Config(
        Starlette(routes=[upload_route(store)]),
        host="127.0.0.1",
        port=page_port,
        log_level="warning",
    )
)
threading.Thread(target=server.run, daemon=True).start()
time.sleep(1.5)

work = Path(tempfile.mkdtemp())
os.chdir(work)
os.makedirs("files", exist_ok=True)
open("files/bon.pdf", "wb").write(b"%PDF-1.7 " + os.urandom(3000))
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
    for i in range(3):
        z.writestr(f"photos/SKU-{i}.jpg", os.urandom(7 * MiB))
open("files/photos.zip", "wb").write(buf.getvalue())
open("files/huge.mov", "wb").write(b"\0" * (26 * MiB))

# The server refuses it too, should a page not.
req = urllib.request.Request(
    f"{page}/s3/put",
    data=json.dumps({"name": "huge.mov", "size": 26 * MiB}).encode(),
    headers={"content-type": "application/json"},
    method="POST",
)
try:
    plain.open(req)
    server_refused = False
except urllib.error.HTTPError as e:
    server_refused = e.code == 413 and json.loads(e.read())["error"] == "too_large"

r = subprocess.run(
    ["node", str(HERE / "browser.js"), page],
    capture_output=True,
    text=True,
    timeout=180,
    env={**os.environ, "NODE_PATH": os.environ.get("NODE_PATH", "/opt/node22/lib/node_modules")},
)
print(r.stdout[-3000:], r.stderr[-3000:])
files = asyncio.run(store.batch_files(batch, "alice"))
print("BATCH:", [(f.name, f.size) for f in files])
_, data = asyncio.run(store.batch_read(batch, "alice", "photos.zip/photos/SKU-1.jpg"))
names = {f.name for f in files}
want = {"bon.pdf", "photos.zip", *(f"photos.zip/photos/SKU-{i}.jpg" for i in range(3))}
parts = int(next((ln.split()[1] for ln in r.stdout.splitlines() if ln.startswith("PARTS:")), 0))
checks = {
    "the PDF and the zip arrived, the video did not": names == want,
    "the page said so": "Done." in r.stdout,
    "the page refused the video": "huge.mov is over 25 MB" in r.stdout,
    "the server refuses it too": server_refused,
    "the zip went up in parts": parts >= 2,
    "a member read by range is whole": len(data) == 7 * MiB,
    "the browser ran cleanly": r.returncode == 0 and "ERRORS: []" in r.stdout,
}
for name, ok in checks.items():
    print("PASS" if ok else "FAIL", name)
moto.terminate()
ok = all(checks.values())
print("E2E", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
