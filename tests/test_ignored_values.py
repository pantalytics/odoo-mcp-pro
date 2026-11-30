"""Create and write refuse values Odoo would drop without saying so (#180)."""

from unittest.mock import MagicMock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.field_hints import ignored_values_error

FIELDS = {
    "id": {"type": "integer", "readonly": True, "store": True},
    "name": {"type": "char", "readonly": False, "store": True},
    "email": {"type": "char", "readonly": False, "store": True},
    # computed, not stored, no inverse: Odoo drops a value for it
    "display_name": {"type": "char", "readonly": True, "store": False},
    # computed with an inverse: writable though not stored
    "password": {"type": "char", "readonly": False, "store": False},
    # readonly in the view but stored: the ORM writes it
    "state": {"type": "selection", "readonly": True, "store": True},
}


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.is_authenticated = True
    conn._base_url = "http://localhost:8069"
    conn.fields_get.return_value = FIELDS
    conn.read.return_value = [{"id": 7, "name": "X", "display_name": "X"}]
    conn.create.return_value = 7
    conn.create_bulk.return_value = [7, 8]
    return conn


@pytest.fixture
def handler(connection):
    app = MagicMock()
    app.tool = MagicMock(return_value=lambda f: f)
    return OdooToolHandler(app=app, connection=connection, access_controller=MagicMock())


class TestIgnoredValuesError:
    def test_writable_fields_pass(self, connection):
        assert (
            ignored_values_error(connection, "res.partner", ["name", "password", "state"]) is None
        )

    def test_computed_readonly_field_is_refused(self, connection):
        error = ignored_values_error(connection, "res.partner", ["name", "display_name"])
        assert isinstance(error, ValidationError)
        assert "Field 'display_name' is computed and read-only on res.partner" in str(error)
        assert "would not be saved" in str(error)

    def test_unknown_field_is_refused_with_close_names(self, connection):
        error = ignored_values_error(connection, "res.partner", ["emial"])
        assert "Unknown field 'emial' on res.partner (did you mean email?)" in str(error)

    def test_unreadable_fields_get_passes(self, connection):
        connection.fields_get.side_effect = Exception("no access")
        assert ignored_values_error(connection, "res.partner", ["whatever"]) is None


class TestToolsRefuse:
    @pytest.mark.asyncio
    async def test_record_create(self, handler, connection):
        with pytest.raises(ValidationError, match="display_name"):
            await handler._handle_create_record_tool(
                "res.partner", {"name": "X", "display_name": "Y"}
            )
        connection.create.assert_not_called()

    @pytest.mark.asyncio
    async def test_record_update(self, handler, connection):
        with pytest.raises(ValidationError, match="Unknown field 'nmae'"):
            await handler._handle_update_record_tool("res.partner", 7, {"nmae": "X"})
        connection.write.assert_not_called()

    @pytest.mark.asyncio
    async def test_records_create_checks_every_row(self, handler, connection):
        with pytest.raises(ValidationError, match="display_name"):
            await handler._handle_create_records_tool(
                "res.partner", [{"name": "A"}, {"name": "B", "display_name": "C"}]
            )
        connection.create_bulk.assert_not_called()

    @pytest.mark.asyncio
    async def test_records_update(self, handler, connection):
        with pytest.raises(ValidationError, match="display_name"):
            await handler._handle_update_records_tool("res.partner", [7], {"display_name": "X"})
        connection.write.assert_not_called()

    @pytest.mark.asyncio
    async def test_valid_values_still_write(self, handler, connection):
        result = await handler._handle_create_record_tool("res.partner", {"name": "X"})
        assert result["success"] is True
        connection.create.assert_called_once()
