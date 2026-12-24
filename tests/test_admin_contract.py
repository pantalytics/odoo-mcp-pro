"""The names the private admin package imports from this one.

`odoo-mcp-pro-admin` pins this package by tag and imports the symbols below
(CLAUDE.md, "Admin imports from public"). A rename here breaks the admin the
day the pin moves, and nothing in this repository would notice. This file is
that notice: change a line here only together with the admin repository.
"""

from __future__ import annotations

import importlib
import inspect
import logging

import pytest

# (module, attribute) pairs the admin package imports by name.
ADMIN_IMPORTS = [
    ("mcp_server_odoo.access_control", "AccessController"),
    ("mcp_server_odoo.classification", "is_odoo_platform_host"),
    ("mcp_server_odoo.config", "OdooConfig"),
    ("mcp_server_odoo.connection_protocol", "OdooConnectionProtocol"),
    ("mcp_server_odoo.detection", "detect_odoo"),
    ("mcp_server_odoo.error_handling", "ValidationError"),
    ("mcp_server_odoo.error_handling", "as_tool_error"),
    ("mcp_server_odoo.error_handling", "as_resource_error"),
    ("mcp_server_odoo.dial_guard", "GuardedTransport"),
    ("mcp_server_odoo.dial_guard", "guard_dials"),
    ("mcp_server_odoo.downloads", "DownloadStore"),
    ("mcp_server_odoo.downloads", "download_route"),
    ("mcp_server_odoo.uploads", "UploadStore"),
    ("mcp_server_odoo.uploads", "upload_route"),
    # ADR 0005: admin builds the store from the same settings and mounts the
    # same upload_route; with a bucket it serves the Uppy page and signing.
    ("mcp_server_odoo.upload_s3", "S3UploadStore"),
    ("mcp_server_odoo.upload_s3", "upload_store"),
    ("mcp_server_odoo.config", "load_upload_s3_settings"),
    # S3Settings stays here although the signing moved to odoo-open-file-upload.
    ("mcp_server_odoo.s3_sign", "S3Settings"),
    ("mcp_server_odoo.exceptions", "BLOCKED"),
    ("mcp_server_odoo.exceptions", "OdooConnectionError"),
    ("mcp_server_odoo.exceptions", "OdooExecutionError"),
    ("mcp_server_odoo.exceptions", "OdooTimeoutError"),
    ("mcp_server_odoo.odoo_connection", "OdooConnection"),
    ("mcp_server_odoo.odoo_json2_connection", "OdooJSON2Connection"),
    ("mcp_server_odoo.performance", "PerformanceManager"),
    ("mcp_server_odoo.resources", "OdooResourceHandler"),
    ("mcp_server_odoo.safe_fetch", "is_unreachable_host"),
    ("mcp_server_odoo.server", "SERVER_VERSION"),
    ("mcp_server_odoo.server", "STREAMABLE_HTTP_OPTIONS"),
    ("mcp_server_odoo.server", "create_fastmcp_app"),
    ("mcp_server_odoo.skills", "SkillCallHook"),
    ("mcp_server_odoo.tools", "OdooToolHandler"),
    ("mcp_server_odoo.tools", "_current_sub"),
    ("mcp_server_odoo.tools._common", "odoo_error_as_validation"),
    ("mcp_server_odoo.tools._common", "run_blocking"),
    ("mcp_server_odoo.version_detect", "JSON2_MIN_VERSION"),
    ("mcp_server_odoo.version_detect", "detect_api_version"),
    ("mcp_server_odoo.xmlrpc_transport", "DEFAULT_XMLRPC_TIMEOUT"),
    ("mcp_server_odoo.xmlrpc_transport", "transport_for_url"),
]


@pytest.mark.parametrize("module,name", ADMIN_IMPORTS)
def test_admin_import_exists(module, name):
    assert hasattr(importlib.import_module(module), name), f"{module}.{name} is gone"


def test_create_fastmcp_app_signature():
    from mcp_server_odoo.server import create_fastmcp_app

    params = inspect.signature(create_fastmcp_app).parameters
    for kw in ("auth", "token_verifier", "extra_instructions", "on_skill_call", "file_uploads"):
        assert kw in params, kw
        assert params[kw].kind is inspect.Parameter.KEYWORD_ONLY


def test_upload_store_takes_the_settings_admin_passes():
    from mcp_server_odoo.upload_s3 import upload_store

    params = inspect.signature(upload_store).parameters
    assert list(params) == ["public_url", "settings"]


def test_the_bucket_store_is_what_admin_builds_and_mounts():
    """Admin: upload_store(public_url, load_upload_s3_settings()), then
    asgi_app.routes.insert(0, upload_route(store)): one Route, built from the
    five settings, a partial setting a ValueError naming what is missing. The
    signing underneath is odoo-open-file-upload's; none of that reaches admin."""
    from starlette.routing import Route

    from mcp_server_odoo.config import UPLOAD_S3_VARS, load_upload_s3_settings
    from mcp_server_odoo.s3_sign import S3Settings
    from mcp_server_odoo.upload_s3 import S3UploadStore, upload_store
    from mcp_server_odoo.uploads import upload_route

    env = dict(
        zip(
            UPLOAD_S3_VARS.values(),
            ["https://fsn1.example.com", "fsn1", "b", "k", "s"],
            strict=True,
        )
    )
    settings = load_upload_s3_settings(env)
    assert isinstance(settings, S3Settings)
    assert settings == S3Settings("https://fsn1.example.com", "fsn1", "b", "k", "s")
    store = upload_store("https://mcp.example.com", settings)
    assert isinstance(store, S3UploadStore)
    route = upload_route(store)
    assert isinstance(route, Route) and route.path == "/uploads/{token}{rest:path}"
    with pytest.raises(ValueError, match="missing"):
        load_upload_s3_settings({k: v for k, v in env.items() if "SECRET" not in k})


def test_streamable_http_options():
    from mcp_server_odoo.server import STREAMABLE_HTTP_OPTIONS

    assert STREAMABLE_HTTP_OPTIONS == {"stateless_http": True, "json_response": True}


def test_handler_hooks_exist():
    from mcp_server_odoo.resources import OdooResourceHandler
    from mcp_server_odoo.tools import OdooToolHandler

    assert inspect.iscoroutinefunction(OdooToolHandler._get_user_context)
    assert callable(OdooToolHandler._track_usage)
    assert callable(OdooToolHandler.tool)
    # server_info_get lists the workspace's connections through this hook
    assert inspect.iscoroutinefunction(OdooToolHandler._available_connections)
    assert inspect.iscoroutinefunction(OdooResourceHandler._get_user_context)


# admin's secret_fields.py silences DEBUG on these logger names while a secret
# is written. A module that moves makes that filter match nothing, and the
# secret's request body reaches the DEBUG log.
SECRET_QUIET_LOGGERS = {
    "mcp_server_odoo.odoo_json2_connection": "mcp_server_odoo.odoo_json2_connection",
    "mcp_server_odoo.odoo_json2_orm": "mcp_server_odoo.odoo_json2_orm",
    "mcp_server_odoo.odoo_connection.orm": "mcp_server_odoo.odoo_connection.orm",
}


@pytest.mark.parametrize("module", sorted(SECRET_QUIET_LOGGERS))
def test_secret_quiet_logger_names(module):
    mod = importlib.import_module(module)
    assert isinstance(mod.logger, logging.Logger)
    assert mod.logger.name == SECRET_QUIET_LOGGERS[module]
