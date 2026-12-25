"""JSON/2 create and write on a model that names its argument differently."""

import pytest

from mcp_server_odoo.exceptions import OdooExecutionError
from mcp_server_odoo.odoo_json2_orm import Json2OrmMixin


class Connection(Json2OrmMixin):
    def __init__(self, argument, status=422):
        self.argument, self.status, self.sent = argument, status, []
        self._fields_cache = {}

    def _call(self, model, method, /, **kwargs):
        self.sent.append(kwargs)
        if self.argument not in kwargs:
            raise OdooExecutionError(
                f"UnprocessableEntity: Missing a required argument: '{self.argument}'",
                error_type="UnprocessableEntity",
                status_code=self.status,
            )
        return [5] if method == "create" else True


def test_write_and_create_go_again_under_the_name_odoo_asks_for():
    connection = Connection("values")
    assert connection.write("account.move.line", [1], {"name": "x"}, context={"lang": "nl_NL"})
    assert connection.sent[-1] == {
        "values": {"name": "x"},
        "ids": [1],
        "context": {"lang": "nl_NL"},
    }
    assert connection.create("x", {"name": "x"}) == 5
    assert connection.create_bulk("x", [{"name": "x"}]) == [5]


def test_the_usual_name_is_sent_once():
    connection = Connection("vals")
    connection.write("res.partner", [1], {"name": "x"})
    assert len(connection.sent) == 1


@pytest.mark.parametrize(("argument", "status"), [("ids", 422), ("values", 500)])
def test_nothing_else_is_sent_again(argument, status):
    connection = Connection(argument)

    def refuse(model, method, /, **kwargs):
        connection.sent.append(kwargs)
        raise OdooExecutionError(
            f"UnprocessableEntity: Missing a required argument: '{argument}'", status_code=status
        )

    connection._call = refuse
    with pytest.raises(OdooExecutionError):
        connection.write("x", [1], {})
    assert len(connection.sent) == 1


def test_xmlrpc_create_takes_the_same_call_as_json2():
    from mcp_server_odoo.odoo_connection.orm import OdooConnectionOrmMixin

    sent = []
    connection = type(
        "C", (OdooConnectionOrmMixin,), {"execute_kw": lambda self, *a: sent.append(a) or [3]}
    )()
    assert connection.call_method("x", "create", vals_list=[{"a": 1}], context={"b": 2}) == [3]
    assert sent == [("x", "create", [[{"a": 1}]], {"context": {"b": 2}})]
