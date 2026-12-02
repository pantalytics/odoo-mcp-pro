"""One curl handle per JSON/2 connection, however many threads call it.

curl_cffi's Session gives every thread its own curl handle by default, and
close() frees only the calling thread's. Behind a 64-thread executor every
cached connection grew to 64 handles, each with TLS state and an idle socket,
until the process ran out of memory (odoo-mcp-pro-admin#754). These tests run
real curl_cffi against a local HTTP server.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.exceptions import OdooConnectionError
from mcp_server_odoo.odoo_json2_connection import OdooJSON2Connection
from tests.helpers.json2_fixtures import json2_config  # noqa: F401


class _FakeOdoo(BaseHTTPRequestHandler):
    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # /web/version
        self._json({"version": "19.0", "version_info": [19, 0, 0, "final", 0, ""]})

    def do_POST(self):  # /json/2/<model>/<method>
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._json([1, 2, 3])

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_odoo():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOdoo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_one_curl_handle_however_many_threads_call(fake_odoo):
    conn = OdooJSON2Connection(
        OdooConfig(url=fake_odoo, api_key="k", database="db", api_version="json2")
    )
    conn.connect()
    session = conn._client

    # One call at a time, as run_blocking does in production; each lands on
    # whichever of the pool's threads is free. Record the curl handle each
    # thread used.
    one_at_a_time = threading.Lock()
    used: dict[int, int] = {}

    def call(_):
        with one_at_a_time:
            result = conn._call("res.partner", "search")
            used[threading.get_ident()] = id(session.curl)
            return result

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(call, range(64)))

    assert results == [[1, 2, 3]] * 64
    assert len(used) > 1, "the calls should have spread over several threads"
    assert len(set(used.values())) == 1

    handle = session.curl
    conn.disconnect()
    assert handle._curl is None  # curl_easy_cleanup ran


def test_disconnect_never_closes_a_handle_in_use(json2_config):  # noqa: F811
    """A request still running (its task was cancelled) holds the lock;
    disconnect must neither wait for it nor free the handle under it."""
    conn = OdooJSON2Connection(json2_config)
    conn._connected = True
    client = MagicMock()
    conn._client = client

    with conn._client_lock:
        conn.disconnect()
        client.close.assert_not_called()

    assert conn._client is None
    assert not conn.is_connected


def test_a_call_queued_behind_a_disconnect_fails_clearly(json2_config):  # noqa: F811
    """A call that took the client, then waited while disconnect() ran, says
    the connection closed instead of sending on a session that is gone."""
    conn = OdooJSON2Connection(json2_config)
    conn._connected = True
    client = MagicMock()
    conn._client = client

    conn._client_lock.acquire()
    result = {}

    def call():
        try:
            conn._call("res.partner", "search")
        except OdooConnectionError as e:
            result["error"] = str(e)

    t = threading.Thread(target=call)
    t.start()
    t.join(0.2)  # the call is now waiting for the lock with the old client
    conn.disconnect()
    conn._client_lock.release()
    t.join(5)

    assert result["error"] == "Connection was closed. Try again."
    client.post.assert_not_called()
