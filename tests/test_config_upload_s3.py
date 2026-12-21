"""ODOO_MCP_UPLOAD_S3_*: all five or none; partial is an error at startup."""

import pytest

from mcp_server_odoo.config import UPLOAD_S3_VARS, OdooConfig, load_upload_s3_settings

FULL = {
    "ODOO_MCP_UPLOAD_S3_ENDPOINT": "https://fsn1.your-objectstorage.com",
    "ODOO_MCP_UPLOAD_S3_REGION": "fsn1",
    "ODOO_MCP_UPLOAD_S3_BUCKET": "uploads",
    "ODOO_MCP_UPLOAD_S3_ACCESS_KEY": "key",
    "ODOO_MCP_UPLOAD_S3_SECRET_KEY": "secret",
}


def test_none_set_keeps_uploads_in_memory():
    assert load_upload_s3_settings({}) is None
    assert load_upload_s3_settings({k: " " for k in FULL}) is None


def test_all_five_make_the_bucket():
    settings = load_upload_s3_settings(FULL)
    assert settings.host == "uploads.fsn1.your-objectstorage.com"
    assert sorted(UPLOAD_S3_VARS.values()) == sorted(FULL)


@pytest.mark.parametrize("missing", sorted(FULL))
def test_a_partial_bucket_is_an_error_naming_what_is_missing(missing):
    env = {k: v for k, v in FULL.items() if k != missing}
    with pytest.raises(ValueError, match=missing):
        load_upload_s3_settings(env)


def test_the_bucket_needs_a_public_address():
    settings = load_upload_s3_settings(FULL)
    with pytest.raises(ValueError, match="ODOO_MCP_PUBLIC_URL"):
        OdooConfig(url="https://acme.odoo.com", api_key="k", upload_s3=settings)
    OdooConfig(
        url="https://acme.odoo.com",
        api_key="k",
        public_url="https://mcp.example.com",
        upload_s3=settings,
    )


def test_load_config_reads_them(monkeypatch):
    from mcp_server_odoo.config import load_config

    monkeypatch.setenv("ODOO_URL", "https://acme.odoo.com")
    monkeypatch.setenv("ODOO_API_KEY", "k")
    monkeypatch.setenv("ODOO_MCP_PUBLIC_URL", "https://mcp.example.com")
    for k, v in FULL.items():
        monkeypatch.setenv(k, v)
    assert load_config().upload_s3.bucket == "uploads"
    monkeypatch.delenv("ODOO_MCP_UPLOAD_S3_REGION")
    with pytest.raises(ValueError, match="REGION"):
        load_config()
