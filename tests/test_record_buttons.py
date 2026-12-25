"""record_get(buttons=True): the buttons of a form and the methods behind them."""

import json
from unittest.mock import Mock

import pytest

from mcp_server_odoo.error_handling import ValidationError
from mcp_server_odoo.tools import OdooToolHandler
from mcp_server_odoo.tools.buttons import button_methods, record_buttons

FORM_17 = """<form><header>
  <button name="action_confirm" type="object" string="Confirm" invisible="state != 'draft'"/>
  <button name="action_draft" type="object" string="Set to Draft"
          invisible="state not in ['cancel', 'sent'] or not partner_id"/>
  <button name="action_send" type="object" string="Send" invisible="context.get('x')"
          context="{'mark': True}" confirm="Sure?"/>
  <button name="42" type="action" string="Create Invoice" invisible="state == 'draft'"/>
  <button special="cancel" string="Close"/>
  </header>
  <div invisible="state == 'draft'"><button name="in_hidden_div" type="object" string="H"/></div>
  <button name="action_view" type="object" class="oe_stat_button"/>
  <field name="line_ids"><list><button name="line_do" type="object" string="L"/></list></field>
  <button name="plain" type="object"><span>Plain  text</span></button>
</form>"""

# Odoo itself turns `attrs`, `states` and `invisible` into this before it answers.
FORM_16 = """<form><header>
  <button name="a" type="object" string="A"
     modifiers='{"invisible": [["state", "not in", ["draft", "sent"]]]}'/>
  <button name="b" type="object" string="B"
     modifiers='{"invisible": [["state", "not in", ["done"]]]}'/>
  <button name="c" type="object" string="C"
     modifiers='{"invisible": ["|", ["state", "=", "draft"], ["partner_id", "=", false]]}'/>
  <button name="d" type="object" string="D"
     modifiers='{"invisible": [["state", "!=", "draft"]], "readonly": []}'/>
  <button name="e" type="object" string="E" modifiers='{"invisible": true}'/>
  <button name="f" type="object" string="F" modifiers='{"readonly": true}'/>
</header></form>"""


def _connection(arch, toolbar=None, old=False):
    def call_method(model, method, /, ids=None, **kwargs):
        if method == "get_views":
            if old:
                raise Exception("type object 'x' has no attribute 'get_views'")
            return {"views": {"form": {"arch": arch, "toolbar": toolbar or {}}}}
        if method == "load_views":
            return {"fields_views": {"form": {"arch": arch, "toolbar": toolbar or {}}}}
        raise AssertionError(method)

    row = {"id": 1, "display_name": "S1", "state": "draft", "partner_id": [7, "X"]}
    connection = Mock(is_authenticated=True, _base_url="http://odoo")
    connection.call_method = call_method
    connection.fields_get.return_value = {k: {"type": "char"} for k in row}
    connection.read.return_value = [row]
    connection.search_read.return_value = [{"id": 5, "name": "Mark"}]
    return connection


def test_only_the_visible_buttons_with_their_methods():
    buttons = record_buttons(_connection(FORM_17), "sale.order", 1)
    assert [b["label"] for b in buttons] == ["Confirm", "Send", "Plain text"]
    assert buttons[0] == {"label": "Confirm", "method": "action_confirm"}
    assert buttons[1]["hidden_when"] == "context.get('x')"
    assert buttons[1]["context"] == "{'mark': True}" and buttons[1]["confirm"] == "Sure?"


def test_the_conditions_of_odoo_16_and_before():
    buttons = record_buttons(_connection(FORM_16, old=True), "sale.order", 1)
    assert [b["label"] for b in buttons] == ["A", "D", "F"]


def test_the_action_menu_says_how_to_run_a_server_action():
    toolbar = {"action": [{"id": 5, "name": "Mark as sent"}, {"id": 6, "name": "A window"}]}
    mark, window = record_buttons(_connection("<form/>", toolbar), "sale.order", 1)
    assert mark["label"] == "Mark as sent" and mark["ids"] == [5]
    assert mark["kwargs"]["context"]["active_ids"] == [1]
    assert window == {"label": "A window", "opens_action": "6"}


def test_a_form_with_entities_is_not_parsed():
    arch = '<!DOCTYPE x [<!ENTITY a "b">]><form/>'
    with pytest.raises(ValidationError):
        record_buttons(_connection(arch), "x", 1)
    assert button_methods(_connection(arch), "x") == []


@pytest.mark.asyncio
async def test_record_get_carries_them_only_when_asked():
    app = Mock()
    app.tool = Mock(side_effect=lambda **kw: lambda func: func)
    handler = OdooToolHandler(app, _connection(FORM_17), Mock(), Mock(url="http://odoo"))
    plain = await handler._handle_get_record_tool("sale.order", 1, ["state"])
    assert plain.buttons is None
    asked = await handler._handle_get_record_tool("sale.order", 1, ["state"], buttons=True)
    assert json.loads(asked.model_dump_json())["buttons"][0]["method"] == "action_confirm"


def test_a_wizard_button_drawn_twice_is_named_once():
    from unittest.mock import Mock

    from mcp_server_odoo.tools.buttons import button_methods

    button = '<button type="object" name="action_send_mail" string="Send"/>'
    connection = Mock()
    connection.call_method.return_value = {
        "views": {"form": {"arch": f"<form>{button}<footer>{button}</footer></form>"}}
    }
    assert button_methods(connection, "mail.compose.message") == [("Send", "action_send_mail")]
