"""Tests for OdooJSON2Connection.

Unit tests use a mocked curl_cffi Session; integration tests require
a running Odoo 19 instance with ODOO_API_VERSION=json2.

Shared fixtures live in tests/helpers/json2_fixtures.py.
ORM and integration tests live in tests/test_json2_orm.py.
"""

# ruff: noqa: F811 -- fixture parameters intentionally shadow imported fixtures

from unittest.mock import MagicMock, patch

import pytest
from curl_cffi import requests as cffi_requests
from curl_cffi.requests.errors import RequestsError

from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.odoo_json2_connection import (
    OdooConnectionError,
    OdooExecutionError,
    OdooJSON2Connection,
)
from tests.helpers.json2_fixtures import (  # noqa: F401
    _error_response,
    _ok_response,
    connected_json2,
    json2_config,
)

# ---------------------------------------------------------------------------
# Init tests
# ---------------------------------------------------------------------------


class TestOdooJSON2Init:
    """Test OdooJSON2Connection initialization."""

    def test_init_valid_config(self, json2_config):
        conn = OdooJSON2Connection(json2_config)
        assert conn._base_url == "http://localhost:8069"
        assert conn._json2_url == "http://localhost:8069/json/2"
        assert not conn.is_connected
        assert not conn.is_authenticated

    def test_init_invalid_scheme(self):
        with pytest.raises((OdooConnectionError, ValueError)):
            OdooJSON2Connection(OdooConfig(url="ftp://localhost", api_key="k", api_version="json2"))

    def test_init_missing_hostname(self):
        with pytest.raises(OdooConnectionError, match="missing hostname"):
            OdooJSON2Connection(OdooConfig(url="http://", api_key="k", api_version="json2"))

    def test_build_headers_with_database(self, connected_json2):
        conn, _ = connected_json2
        headers = conn._build_headers()
        assert headers["Authorization"] == "Bearer test_api_key"
        assert headers["X-Odoo-Database"] == "testdb"
        assert "application/json" in headers["Content-Type"]

    def test_build_headers_without_database(self, json2_config):
        conn = OdooJSON2Connection(json2_config)
        conn._database = None
        headers = conn._build_headers()
        assert "X-Odoo-Database" not in headers


# ---------------------------------------------------------------------------
# _call tests
# ---------------------------------------------------------------------------


class TestOdooJSON2Call:
    """Test the low-level _call method."""

    def test_call_not_connected_raises(self, json2_config):
        conn = OdooJSON2Connection(json2_config)
        with pytest.raises(OdooConnectionError, match="Not connected"):
            conn._call("res.partner", "search", domain=[])

    def test_call_200_returns_json(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _ok_response([1, 2, 3])

        result = conn._call("res.partner", "search", domain=[])

        assert result == [1, 2, 3]
        mock_client.post.assert_called_once()
        call_url = mock_client.post.call_args[0][0]
        assert call_url == "http://localhost:8069/json/2/res.partner/search"

    @pytest.mark.parametrize(
        "model, method",
        [
            ("res.partner", "../ir.mail_server/search_count"),
            ("res.partner", "../res.users/context_get"),
            ("res.partner", "read?x=1"),
            ("res.partner", "read#x"),
            ("res.partner", "%2e%2e/res.users/read"),
            ("res.partner", "..\\res.users\\read"),
            ("res.partner", " read"),
            ("res.partner", "read\n"),
            ("res.partner", ""),
            ("res.partner", "réad"),
            ("..", "read"),
            ("res..partner", "read"),
            ("res.partner/../res.users", "read"),
            ("../../web/session/x", "read"),
            ("", "read"),
            (None, "read"),
        ],
    )
    def test_call_refuses_more_than_a_name(self, connected_json2, model, method):
        """Model and method are URL path parts: "../" reached another model
        than the one whose access was checked. Nothing may leave the server."""
        conn, mock_client = connected_json2
        with pytest.raises(OdooExecutionError, match="is not a valid Odoo"):
            conn._call(model, method)
        mock_client.post.assert_not_called()

    @pytest.mark.parametrize(
        "model, method",
        [
            ("res.partner", "search_read"),
            ("x_studio_model2", "x_do_it"),
            ("base", "has_access"),
            ("account.move.line", "action_2_post"),
        ],
    )
    def test_call_accepts_every_plain_name(self, connected_json2, model, method):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _ok_response(True)
        assert conn._call(model, method) is True
        assert mock_client.post.call_args[0][0].endswith(f"/json/2/{model}/{method}")

    def test_call_401_raises(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _error_response(401, {"message": "Invalid token"})
        with pytest.raises(OdooExecutionError, match="Authentication failed"):
            conn._call("res.partner", "search", domain=[])

    def test_call_403_raises(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _error_response(403, {"message": "Access denied"})
        with pytest.raises(OdooExecutionError, match="Access denied"):
            conn._call("res.partner", "search", domain=[])

    def test_call_opaque_403_is_blocked_not_access_error(self, connected_json2):
        """nginx's 403 page is a firewall, not Odoo saying "no rights"."""
        conn, mock_client = connected_json2
        mock_client.post.return_value = _error_response(
            403, text="<html><head><title>403 Forbidden</title></head></html>"
        )
        with pytest.raises(OdooExecutionError, match="^Blocked: a firewall") as exc_info:
            conn._call("res.partner", "search", domain=[])
        assert exc_info.value.error_type == "Blocked"
        assert exc_info.value.status_code == 403

    def test_call_404_raises(self, connected_json2):
        conn, mock_client = connected_json2
        # Odoo 19's own body for an unknown model (addons/rpc json2.py)
        mock_client.post.return_value = _error_response(
            404,
            {
                "name": "werkzeug.exceptions.NotFound",
                "message": "the model 'res.partnr' does not exist",
            },
        )
        with pytest.raises(
            OdooExecutionError, match="^NotFound: The model 'res.partnr' does not exist$"
        ) as exc_info:
            conn._call("res.partnr", "search", domain=[])
        assert exc_info.value.error_type == "NotFound"
        assert exc_info.value.status_code == 404

    def test_call_422_raises(self, connected_json2):
        conn, mock_client = connected_json2
        # A business rule, not a malformed request: Odoo sends UserError and
        # its subclasses as 422, so the name matters more than the status
        mock_client.post.return_value = _error_response(
            422,
            {
                "name": "odoo.exceptions.ValidationError",
                "message": "The VAT number is not valid",
            },
        )
        with pytest.raises(
            OdooExecutionError, match="^ValidationError: The VAT number is not valid$"
        ) as exc_info:
            conn._call("res.partner", "write", ids=[1], vals={"vat": "x"})
        assert exc_info.value.error_type == "ValidationError"

    def test_call_422_without_name_falls_back_on_status(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _error_response(422, {"message": "Invalid domain"})
        with pytest.raises(OdooExecutionError, match="^UserError: Invalid domain$"):
            conn._call("res.partner", "search", domain=[])

    def test_call_500_opaque_body_is_connection_error(self, connected_json2):
        conn, mock_client = connected_json2
        # No JSON/2 envelope: a proxy/gateway answered, not Odoo. Transport
        # failure, so retryable -- not an OdooExecutionError.
        mock_client.post.return_value = _error_response(500, text="Internal Server Error")
        with pytest.raises(OdooConnectionError, match="Server error") as exc_info:
            conn._call("res.partner", "search", domain=[])
        assert not isinstance(exc_info.value, OdooExecutionError)

    def test_call_500_with_odoo_envelope_is_execution_error(self, connected_json2):
        conn, mock_client = connected_json2
        # Odoo's own JSON/2 fault envelope: a server-side application error.
        mock_client.post.return_value = _error_response(
            500, {"name": "psycopg2.errors.UniqueViolation", "message": "duplicate key value"}
        )
        with pytest.raises(OdooExecutionError, match="^UniqueViolation: Duplicate key value$"):
            conn._call("res.partner", "search", domain=[])

    def test_call_502_gateway_is_connection_error(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _error_response(502, text="<html>Bad Gateway</html>")
        with pytest.raises(OdooConnectionError, match="Server error") as exc_info:
            conn._call("res.partner", "search", domain=[])
        assert not isinstance(exc_info.value, OdooExecutionError)

    def test_call_timeout_raises(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.side_effect = RequestsError("operation timed out")
        # A timeout is transport-level, not an application fault Odoo returned.
        with pytest.raises(OdooConnectionError, match="Request timeout") as exc_info:
            conn._call("res.partner", "search", domain=[])
        assert not isinstance(exc_info.value, OdooExecutionError)

    def test_call_connect_error_raises(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.side_effect = RequestsError("could not connect to host")
        # The request never reached Odoo, so it stays a retryable connection
        # error and must NOT be classified as an execution fault.
        with pytest.raises(OdooConnectionError, match="Connection failed") as exc_info:
            conn._call("res.partner", "search", domain=[])
        assert not isinstance(exc_info.value, OdooExecutionError)

    def test_call_filters_none_kwargs(self, connected_json2):
        conn, mock_client = connected_json2
        mock_client.post.return_value = _ok_response([1])

        conn._call("res.partner", "search", domain=[], limit=5, offset=None)

        _, kwargs = mock_client.post.call_args
        body = kwargs["json"]
        assert "limit" in body
        assert "offset" not in body


# ---------------------------------------------------------------------------
# Lifecycle tests
# ---------------------------------------------------------------------------


class TestOdooJSON2Lifecycle:
    """Test connect / disconnect / authenticate."""

    def test_connect_success(self, json2_config):
        conn = OdooJSON2Connection(json2_config)

        with patch.object(conn, "_fetch_version", return_value={"server_version": "19.0"}):
            with patch(
                "mcp_server_odoo.odoo_json2_connection.cffi_requests.Session"
            ) as mock_session_cls:
                mock_instance = MagicMock()
                mock_session_cls.return_value = mock_instance
                conn.connect()

        assert conn.is_connected
        assert conn._version == {"server_version": "19.0"}

    def test_connect_already_connected(self, json2_config, caplog):
        conn = OdooJSON2Connection(json2_config)
        conn._connected = True

        conn.connect()
        assert "Already connected" in caplog.text

    def test_connect_version_fails(self, json2_config):
        conn = OdooJSON2Connection(json2_config)

        with patch.object(conn, "_fetch_version", side_effect=OdooConnectionError("no version")):
            with patch("mcp_server_odoo.odoo_json2_connection.cffi_requests.Session"):
                with pytest.raises(OdooConnectionError, match="no version"):
                    conn.connect()

        assert not conn.is_connected

    def test_disconnect_clears_state(self, connected_json2):
        conn, mock_client = connected_json2
        conn.disconnect()

        assert not conn.is_connected
        assert not conn.is_authenticated
        assert conn.uid is None
        assert conn.database is None
        mock_client.close.assert_called_once()

    def test_disconnect_not_connected(self, json2_config):
        """Disconnect when not connected is a no-op."""
        conn = OdooJSON2Connection(json2_config)
        conn.disconnect()  # should not raise
        assert not conn.is_connected

    def test_authenticate_not_connected(self, json2_config):
        conn = OdooJSON2Connection(json2_config)
        with pytest.raises(OdooConnectionError, match="Not connected"):
            conn.authenticate()

    def test_authenticate_no_api_key(self, json2_config):
        conn = OdooJSON2Connection(json2_config)
        conn._connected = True
        conn._client = MagicMock(spec=cffi_requests.Session)
        conn._client.headers = {}
        conn.config.api_key = None

        with pytest.raises(
            OdooConnectionError, match="Odoo 19 and later need an API key to connect."
        ):
            conn.authenticate()

    def test_authenticate_non_ascii_api_key_is_named(self, connected_json2):
        """A password pasted as API key (ticket 215: Turkish ş) must not leak
        the HTTP client's latin-1 codec error; say what is wrong instead."""
        conn, mock_client = connected_json2
        conn._authenticated = False
        conn.config.api_key = "korelume-şifre-2026"

        with pytest.raises(OdooConnectionError, match="API key contains a character") as exc:
            conn.authenticate()

        assert "'ş'" in str(exc.value)
        assert "most likely a password" in str(exc.value)
        assert "latin-1" not in str(exc.value)
        mock_client.post.assert_not_called()

    def test_authenticate_non_ascii_database_is_named(self, connected_json2):
        conn, mock_client = connected_json2
        conn._authenticated = False

        with pytest.raises(OdooConnectionError, match="database name contains a character"):
            conn.authenticate(database="şirket")

        mock_client.post.assert_not_called()

    def test_authenticate_success(self, connected_json2):
        conn, mock_client = connected_json2
        # Reset auth state
        conn._authenticated = False
        conn._uid = None

        mock_client.post.return_value = _ok_response({"uid": 42, "lang": "en_US"})

        conn.authenticate()

        assert conn.is_authenticated
        assert conn.uid == 42

    def test_authenticate_no_uid(self, connected_json2):
        conn, mock_client = connected_json2
        conn._authenticated = False
        conn._uid = None

        mock_client.post.return_value = _ok_response({"lang": "en_US"})

        with pytest.raises(OdooConnectionError, match="could not retrieve user ID"):
            conn.authenticate()

    def test_authenticate_names_a_missing_database(self, connected_json2):
        """A wrong database name got Odoo's raw 'No database is selected' HTML
        page. The sentence is pinned: admin passes it through to a hosted member,
        so it names no setting (the standalone server adds ODOO_DB itself)."""
        conn, mock_client = connected_json2
        conn._authenticated = False
        conn.config.database = "nope"
        mock_client.post.return_value = _error_response(
            404, text="<!DOCTYPE html><title>404 Not Found</title><p>No database is selected"
        )

        with pytest.raises(OdooConnectionError) as exc_info:
            conn.authenticate()
        message = str(exc_info.value)
        assert message == "Odoo has no database named 'nope' at this address."

    def test_authenticate_without_a_database_asks_for_one(self, connected_json2):
        conn, mock_client = connected_json2
        conn._authenticated = False
        conn.config.database = None
        mock_client.post.return_value = _error_response(404, text="<html>Not Found</html>")

        with pytest.raises(OdooConnectionError) as exc_info:
            conn.authenticate()
        assert str(exc_info.value) == "Odoo could not tell which database to use at this address."

    def test_context_manager(self, json2_config):
        with (
            patch.object(OdooJSON2Connection, "connect") as mock_connect,
            patch.object(OdooJSON2Connection, "disconnect") as mock_disconnect,
        ):
            with OdooJSON2Connection(json2_config) as conn:
                mock_connect.assert_called_once()
                assert isinstance(conn, OdooJSON2Connection)

            # Python 3.10's GC may call __del__ within this scope, triggering
            # extra disconnect calls. The contract is that __exit__ calls it
            # at least once — assert that, not the exact count.
            mock_disconnect.assert_called()
