"""Odoo 14-18: a wrong or missing database is said in one plain sentence.

Measured on Odoo 17 (XML-RPC): authenticate on a database that does not
exist answers a Fault with PostgreSQL's 'database "nope" does not exist'
under a server traceback. It read as the generic "Authentication failed.
Please check (1)...(3)", and an empty ODOO_DB pointed at "Advanced settings
on the setup page", which the standalone server does not have. Odoo 19 says
"Odoo has no database named 'nope' at this address." and the standalone
server adds "Check ODOO_DB"; 17 now says the same.
"""

import urllib.error
from unittest.mock import Mock, patch
from xmlrpc.client import Fault

import pytest

from mcp_server_odoo.config import OdooConfig
from mcp_server_odoo.exceptions import OdooConnectionError
from mcp_server_odoo.odoo_connection import OdooConnection
from mcp_server_odoo.server import OdooMCPServer

ODOO_17_FAULT = (
    'Traceback (most recent call last):\n  File "/usr/lib/python3/dist-packages/'
    'psycopg2/__init__.py", line 122, in connect\npsycopg2.OperationalError: '
    'connection to server at "db" (172.18.0.2), port 5432 failed: FATAL:  '
    'database "nope" does not exist\n'
)


def _connection(**kwargs) -> OdooConnection:
    conn = OdooConnection(OdooConfig(url="http://odoo.internal:8069", **kwargs))
    conn._connected = True
    common = Mock()
    common.authenticate.side_effect = Fault(1, ODOO_17_FAULT)
    conn._common_proxy = common
    return conn


def test_wrong_database_with_login_and_password_is_one_sentence():
    conn = _connection(username="admin", password="admin", database="nope")
    with pytest.raises(OdooConnectionError) as exc:
        conn.authenticate()
    assert str(exc.value) == "Odoo has no database named 'nope' at this address."


@patch("mcp_server_odoo.odoo_connection.auth.open_url")
def test_wrong_database_with_login_and_api_key_is_one_sentence(urlopen):
    urlopen.side_effect = urllib.error.HTTPError(None, 404, "Not Found", {}, None)
    conn = _connection(username="admin", api_key="k", database="nope")
    with pytest.raises(OdooConnectionError) as exc:
        conn.authenticate()
    assert str(exc.value) == "Odoo has no database named 'nope' at this address."


def test_access_denied_is_still_the_general_refusal():
    conn = _connection(username="admin", password="wrong", database="db")
    conn._common_proxy.authenticate.side_effect = Fault(3, "Access Denied")
    with pytest.raises(OdooConnectionError, match="^Authentication failed"):
        conn.authenticate()


def test_no_database_on_a_self_hosted_odoo_names_no_setup_page():
    conn = _connection(username="admin", password="admin")
    with pytest.raises(OdooConnectionError) as exc:
        conn.authenticate()
    # admin's classify_connect_error keys on this prefix: keep it.
    assert str(exc.value) == "Database name is required for self-hosted Odoo."


def _start(config: OdooConfig, error: Exception) -> str:
    connection = Mock()
    connection.authenticate.side_effect = error
    with (
        patch("mcp_server_odoo.server.detect_api_version", return_value=("xmlrpc", "17.0")),
        patch("mcp_server_odoo.server.OdooConnection", return_value=connection),
    ):
        with pytest.raises(OdooConnectionError) as exc_info:
            OdooMCPServer(config)._ensure_connection()
    return str(exc_info.value)


def test_the_standalone_server_names_odoo_db_on_odoo_17():
    config = OdooConfig(url="http://odoo.internal:8069", username="admin", api_key="k")
    assert _start(
        config, OdooConnectionError("Database name is required for self-hosted Odoo.")
    ) == ("Database name is required for self-hosted Odoo. Set ODOO_DB to your database name.")
    config.database = "nope"
    assert _start(
        config, OdooConnectionError("Odoo has no database named 'nope' at this address.")
    ) == (
        "Odoo has no database named 'nope' at this address. "
        "Check ODOO_DB (leave it empty on Odoo.sh)."
    )
