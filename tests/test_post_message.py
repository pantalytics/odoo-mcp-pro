"""Tests for the message_post chatter tool."""

from __future__ import annotations

import re
from unittest.mock import Mock

import pytest

from mcp_server_odoo.access_control import AccessControlError
from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler

# ---------------------------------------------------------------------------
# Unit tests with a mocked OdooConnection
# ---------------------------------------------------------------------------


class TestPostMessageUnit:
    """Mock-driven tests for message_post argument assembly + return shape."""

    @pytest.fixture
    def mock_app(self):
        app = Mock()
        app.tool = Mock(side_effect=lambda **kwargs: lambda func: func)
        return app

    @pytest.fixture
    def mock_connection(self):
        conn = Mock()
        conn.is_authenticated = True
        conn._base_url = "http://localhost:8169"
        return conn

    @pytest.fixture
    def mock_access_controller(self):
        controller = Mock()
        controller.validate_model_access = Mock()
        return controller

    @pytest.fixture
    def mock_config(self):
        config = Mock()
        config.url = "http://localhost:8169"
        return config

    @pytest.fixture
    def handler(self, mock_app, mock_connection, mock_access_controller, mock_config):
        return OdooToolHandler(mock_app, mock_connection, mock_access_controller, mock_config)

    @pytest.mark.asyncio
    async def test_message_post_kwargs_minimal(self, handler, mock_connection):
        """Default subtype is mt_comment; only body is required in kwargs."""
        # existence check + message read + outlook field probe
        mock_connection.read.side_effect = [
            [{"id": 7}],  # existence check
            [{"subtype_id": [1, "Discussions"], "attachment_ids": []}],  # message readback
        ]
        mock_connection.fields_get.return_value = {}  # no outlook field
        mock_connection.call_method.return_value = 42  # message_post returns mail.message id
        mock_connection.search_read.return_value = []  # no notifications

        result = await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body="<p>hi</p>"
        )

        assert result["success"] is True
        assert result["message_id"] == 42
        assert result["subtype"] == "Discussions"
        assert result["outlook_pro_message_id"] is None
        assert result["notifications"] == []
        assert "nobody was notified and no mail was sent" in result["message"]

        # call_method signature: (model, method, ids=[record_id], **kwargs)
        positional = mock_connection.call_method.call_args.args
        kw = mock_connection.call_method.call_args.kwargs
        assert positional == ("res.partner", "message_post")
        assert kw["ids"] == [7]
        assert kw["body"] == "<p>hi</p>"
        # body_is_html must always be True over RPC, otherwise Odoo HTML-escapes
        # the body and chatter shows literal "&lt;p&gt;..." text.
        assert kw["body_is_html"] is True
        assert kw["subtype_xmlid"] == "mail.mt_comment"
        assert kw["message_type"] == "comment"
        assert "subject" not in kw
        assert "partner_ids" not in kw
        assert "outgoing_email_to" not in kw

    @pytest.mark.asyncio
    async def test_body_preview_echoes_stored_body(self, handler, mock_connection):
        """The result shows what Odoo stored, so an escaped body is visible."""
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [1, "Discussions"], "attachment_ids": [], "body": "<p>Hi</p>"}],
        ]
        mock_connection.fields_get.return_value = {}
        mock_connection.call_method.return_value = 42
        mock_connection.search_read.return_value = []

        result = await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body="<p>Hi</p>"
        )

        assert result["body_preview"] == "<p>Hi</p>"

    @pytest.mark.asyncio
    async def test_body_preview_is_truncated(self, handler, mock_connection):
        """Long bodies are cut: enough to judge the markup, not a second copy."""
        long_body = "<p>" + ("x" * 500) + "</p>"
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [1, "Discussions"], "attachment_ids": [], "body": long_body}],
        ]
        mock_connection.fields_get.return_value = {}
        mock_connection.call_method.return_value = 42
        mock_connection.search_read.return_value = []

        result = await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body=long_body
        )

        assert len(result["body_preview"]) == 200
        assert result["body_preview"].startswith("<p>xxx")

    @pytest.mark.asyncio
    async def test_message_post_kwargs_full(self, handler, mock_connection):
        """All optional kwargs forwarded; cc maps to outgoing_email_to."""
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [2, "Note"], "attachment_ids": [9, 10]}],
        ]
        mock_connection.fields_get.return_value = {"outgoing_email_to": {"type": "char"}}
        mock_connection.call_method.return_value = 99
        mock_connection.search_read.return_value = []

        await handler._handle_post_message_tool(
            model="crm.lead",
            record_id=7,
            body="<p>x</p>",
            subject="Subject",
            partner_ids=[1, 2],
            attachment_ids=[9, 10],
            subtype_xmlid="mail.mt_note",
            cc="extra@example.com",
        )

        kw = mock_connection.call_method.call_args.kwargs
        assert kw["ids"] == [7]
        assert kw["subject"] == "Subject"
        assert kw["partner_ids"] == [1, 2]
        assert kw["attachment_ids"] == [9, 10]
        assert kw["subtype_xmlid"] == "mail.mt_note"
        assert kw["outgoing_email_to"] == "extra@example.com"

    @pytest.mark.asyncio
    async def test_message_post_returns_list_normalised(self, handler, mock_connection):
        """Some transports wrap singleton id in a list — we unwrap."""
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [1, "Discussions"], "attachment_ids": []}],
        ]
        mock_connection.fields_get.return_value = {}
        mock_connection.call_method.return_value = [55]
        mock_connection.search_read.return_value = []

        result = await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body="<p>hi</p>"
        )
        assert result["message_id"] == 55

    @pytest.mark.asyncio
    async def test_outlook_pro_message_id_surfaced(self, handler, mock_connection):
        """When mail.message has x_microsoft_message_id, surface it."""
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [
                {
                    "subtype_id": [1, "Discussions"],
                    "attachment_ids": [],
                    "x_microsoft_message_id": "<AAMkAG...>",
                }
            ],
        ]
        mock_connection.fields_get.return_value = {"x_microsoft_message_id": {"type": "char"}}
        mock_connection.call_method.return_value = 42
        mock_connection.search_read.return_value = []

        result = await handler._handle_post_message_tool(
            model="res.partner", record_id=7, body="<p>hi</p>"
        )
        assert result["outlook_pro_message_id"] == "<AAMkAG...>"

    @pytest.mark.asyncio
    async def test_outlook_probe_uses_the_supported_signature(self, handler, mock_connection):
        """The probe must call fields_get the way the connection protocol
        declares it: fields_get(model, attributes). It used to pass an
        allfields kwarg first and catch the resulting TypeError as a fallback,
        which no implementation ever accepted, so every message_post raised a
        TypeError that callers then swallowed. Anything watching the connection
        (SaaS failure telemetry) recorded that as a failed Odoo call.
        """
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [1, "Discussions"], "attachment_ids": []}],
        ]
        mock_connection.fields_get.return_value = {}
        mock_connection.call_method.return_value = 42
        mock_connection.search_read.return_value = []

        await handler._handle_post_message_tool(model="res.partner", record_id=7, body="<p>hi</p>")

        probe = mock_connection.fields_get.call_args
        assert probe.args == ("mail.message", ["x_microsoft_message_id"])
        assert probe.kwargs == {}

    @pytest.mark.asyncio
    async def test_record_not_found(self, handler, mock_connection):
        # Like Odoo: a read of only ["id"] answers for a missing record too.
        mock_connection.read.side_effect = lambda m, ids, f=None: [{"id": 9}] if f == ["id"] else []
        with pytest.raises(ValidationError, match="Record not found"):
            await handler._handle_post_message_tool(
                model="res.partner", record_id=999, body="<p>x</p>"
            )

    @pytest.mark.asyncio
    async def test_empty_body_rejected(self, handler):
        with pytest.raises(ValidationError, match="body is required"):
            await handler._handle_post_message_tool(model="res.partner", record_id=7, body="")

    @pytest.mark.asyncio
    async def test_access_denied(self, handler, mock_access_controller):
        mock_access_controller.validate_model_access.side_effect = AccessControlError(
            "Access denied to res.partner.write"
        )
        with pytest.raises(ValidationError, match="Access denied"):
            await handler._handle_post_message_tool(
                model="res.partner", record_id=7, body="<p>x</p>"
            )

    @pytest.mark.asyncio
    async def test_notifications_formatted(self, handler, mock_connection):
        """Each mail.notification row is reduced to a flat per-recipient dict."""
        mock_connection.read.side_effect = [
            [{"id": 7}],
            [{"subtype_id": [1, "Discussions"], "attachment_ids": []}],
        ]
        mock_connection.fields_get.return_value = {}
        mock_connection.call_method.return_value = 42
        mock_connection.search_read.return_value = [
            {
                "res_partner_id": [11, "Alice"],
                "notification_type": "email",
                "notification_status": "sent",
                "failure_reason": False,
            },
            {
                "res_partner_id": [12, "Bob"],
                "notification_type": "inbox",
                "notification_status": "ready",
                "failure_reason": False,
            },
        ]

        result = await handler._handle_post_message_tool(
            model="res.partner",
            record_id=7,
            body="<p>hi</p>",
            partner_ids=[11, 12],
        )
        assert len(result["notifications"]) == 2
        assert result["notifications"][0]["partner_name"] == "Alice"
        assert result["notifications"][0]["type"] == "email"
        assert result["notifications"][0]["status"] == "sent"
        assert result["notifications"][1]["partner_name"] == "Bob"
        assert result["notifications"][1]["type"] == "inbox"
        assert result["degraded_details"] == []


# ---------------------------------------------------------------------------
# Integration tests against the live Odoo of the run (ODOO_URL, ODOO_DB,
# ODOO_API_KEY, ODOO_USER; scripts/live_suite.sh sets them). They used to
# read the admin repository's deploy/.env.test for two named containers, so
# they skipped everywhere else.
# ---------------------------------------------------------------------------


def _live_handler():
    """A tool handler on the run's Odoo, and that Odoo's major version."""
    from mcp.server import MCPServer

    from mcp_server_odoo.access_control import AccessController
    from mcp_server_odoo.config import OdooConfig
    from mcp_server_odoo.version_detect import detect_api_version

    from .conftest import live_connection

    config = OdooConfig.from_env()
    api_version, server_version = detect_api_version(config.url)
    config.api_version = api_version
    conn = live_connection(config)
    conn.connect()
    conn.authenticate()
    handler = OdooToolHandler(MCPServer("test"), conn, AccessController(config), config)
    major = re.search(r"(\d+)\.", str(server_version))
    return handler, int(major.group(1)) if major else 0


# The subtype comes back under Odoo's own name, and Odoo 20 renamed both.
_SUBTYPE_NAMES = {
    False: {"comment": "Discussions", "note": "Note"},  # Odoo 14-19
    True: {"comment": "Messages", "note": "Notes"},  # Odoo 20
}


def test_subtype_description_names_both_spellings():
    """The result schema says which name the subtype has on which Odoo."""
    from mcp_server_odoo.schemas import PostMessageResult

    description = PostMessageResult.model_fields["subtype"].description
    for names in _SUBTYPE_NAMES.values():
        for name in names.values():
            assert f"'{name}'" in description
    assert "Odoo 20" in description


def _ensure_test_partner(conn, name: str, email: str) -> int:
    ids = conn.search("res.partner", [("name", "=", name)], limit=1)
    if ids:
        return ids[0]
    return conn.create("res.partner", {"name": name, "email": email})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_integration_note_is_silent():
    """A pure note (mt_note, no recipients) creates 0 notifications, 0 mail.mail."""
    handler, major = _live_handler()
    partner_id = _ensure_test_partner(handler.connection, "post_message_test", "test@example.com")

    result = await handler._handle_post_message_tool(
        model="res.partner",
        record_id=partner_id,
        body="<p>integration note</p>",
        subtype_xmlid="mail.mt_note",
    )
    assert result["success"] is True
    assert result["subtype"] == _SUBTYPE_NAMES[major >= 20]["note"]
    assert result["notifications"] == []
    assert "outlook_pro_message_id" in result


@pytest.mark.integration
@pytest.mark.asyncio
async def test_integration_message_with_partner_notifies_them():
    """Message with explicit recipient creates a notification."""
    handler, major = _live_handler()
    partner_id = _ensure_test_partner(handler.connection, "post_message_test", "test@example.com")
    rcpt_id = _ensure_test_partner(handler.connection, "post_message_rcpt", "rcpt@example.com")

    result = await handler._handle_post_message_tool(
        model="res.partner",
        record_id=partner_id,
        body="<p>integration message</p>",
        partner_ids=[rcpt_id],
    )
    assert result["success"] is True
    assert result["subtype"] == _SUBTYPE_NAMES[major >= 20]["comment"]
    assert any(n["partner_id"] == rcpt_id for n in result["notifications"])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_integration_cc_works_on_19_and_is_refused_before():
    """outgoing_email_to is Odoo 19+; older versions must say so clearly."""
    handler, major = _live_handler()
    partner_id = _ensure_test_partner(handler.connection, "post_message_test", "test@example.com")
    call = handler._handle_post_message_tool(
        model="res.partner",
        record_id=partner_id,
        body="<p>x</p>",
        subtype_xmlid="mail.mt_note",
        cc="extra@example.com",
    )
    if major >= 19:
        result = await call
        assert result["success"] is True
    else:
        # 14-16 drop an unknown keyword and post anyway; 17-18 raise. Both
        # must be refused before posting, in one sentence.
        before = handler.connection.search_count(
            "mail.message", [("model", "=", "res.partner"), ("res_id", "=", partner_id)]
        )
        with pytest.raises(ValidationError, match="cannot send a message to a cc address"):
            await call
        after = handler.connection.search_count(
            "mail.message", [("model", "=", "res.partner"), ("res_id", "=", partner_id)]
        )
        assert after == before


class TestRepairEscapedBody:
    """A body whose markup arrived escaped must never reach a customer as tags."""

    def test_fully_escaped_body_is_unescaped(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        body, repaired = _repair_escaped_body(
            "&lt;p&gt;Hoi Boris,&lt;/p&gt;&lt;p&gt;Groet&lt;/p&gt;"
        )
        assert repaired is True
        assert body == "<p>Hoi Boris,</p><p>Groet</p>"

    def test_escaped_link_survives_the_repair(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        body, repaired = _repair_escaped_body(
            '&lt;p&gt;Zie &lt;a href="https://example.com/x?a=1&amp;amp;b=2"&gt;docs&lt;/a&gt;&lt;/p&gt;'
        )
        assert repaired is True
        assert body == '<p>Zie <a href="https://example.com/x?a=1&amp;b=2">docs</a></p>'

    def test_real_html_is_left_alone(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        original = "<p>Hoi Boris,</p><p>Groet</p>"
        assert _repair_escaped_body(original) == (original, False)

    def test_deliberate_escaped_markup_inside_real_html_is_left_alone(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        original = "<p>Gebruik <code>&lt;p&gt;</code> voor een alinea.</p>"
        assert _repair_escaped_body(original) == (original, False)

    def test_plain_text_without_markup_is_left_alone(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        original = "Hoi Boris, prijs &lt; 100 &amp; op voorraad"
        assert _repair_escaped_body(original) == (original, False)

    def test_empty_body_is_left_alone(self):
        from mcp_server_odoo.tools.messaging import _repair_escaped_body

        assert _repair_escaped_body("") == ("", False)
