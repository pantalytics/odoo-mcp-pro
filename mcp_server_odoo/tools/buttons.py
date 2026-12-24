"""The buttons a person sees on a record's form, with the method behind each.

Odoo keeps them in the form view: which method a button calls and when it is
hidden. Without them a model guesses method names, or looks for them in the
documentation of another version. Odoo already leaves out the buttons the user's
groups may not see; what is left here is the button's own condition, which its
web client evaluates. That is done with the few operators such a condition
uses, never with ``eval``. A condition this cannot read is passed on as text.
"""

from __future__ import annotations

import ast
import operator
import xml.etree.ElementTree as ElementTree
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError
from ._common import logger
from .method_outcome import read_rows

MAX_CONDITION = 200

_COMPARE: Dict[type, Callable[[Any, Any], Any]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_DOMAIN: Dict[str, Callable[[Any, Any], Any]] = {
    "=": operator.eq,
    "==": operator.eq,
    "!=": operator.ne,
    "<>": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "in": lambda a, b: a in b,
    "not in": lambda a, b: a not in b,
}


class _Unknown(Exception):
    """A condition that uses more than the record's own fields."""


def record_buttons(
    connection: OdooConnectionProtocol, model: str, record_id: int
) -> List[Dict[str, Any]]:
    """The visible buttons of one record, header first, then the Action menu."""
    view = _form(connection, model)
    found = list(_walk(_parse(view.get("arch")), []))
    names = sorted({n for _, conditions in found for c in conditions for n in _names(c)})
    rows = read_rows(connection, model, [record_id], names) if names else []
    values = rows[0] if rows else {}
    buttons = []
    for node, conditions in found:
        hidden, unknown = _hidden(conditions, values)
        if not hidden:
            buttons.append(_button(node, unknown))
    return buttons + _menu_actions(connection, model, record_id, view.get("toolbar"))


def button_methods(connection: OdooConnectionProtocol, model: str) -> List[Tuple[str, str]]:
    """(label, method) of a wizard's buttons; [] when its form cannot be read."""
    try:
        nodes = [node for node, _ in _walk(_parse(_form(connection, model).get("arch")), [])]
    except Exception as e:
        logger.debug("no buttons for %s: %s", model, e)
        return []
    found = [(_label(n), str(n.get("name"))) for n in nodes if n.get("type") == "object"]
    return list(dict.fromkeys(found))  # a form may draw a button twice, for a phone too


def _form(connection: OdooConnectionProtocol, model: str) -> Dict[str, Any]:
    """The combined form view. ``get_views`` is Odoo 16 and up, ``load_views``
    is its name on 14 and 15."""
    views = [[False, "form"]]
    options = {"toolbar": True}
    try:
        answer = connection.call_method(model, "get_views", views=views, options=options)
        form = (answer.get("views") or {}).get("form")
    except Exception as e:
        if "get_views" not in str(e):
            raise
        answer = connection.call_method(model, "load_views", views=views, options=options)
        form = (answer.get("fields_views") or {}).get("form")
    return form if isinstance(form, dict) else {}


def _parse(arch: Any) -> ElementTree.Element:
    if not isinstance(arch, str) or "<!DOCTYPE" in arch or "<!ENTITY" in arch:
        raise ValidationError("This model has no form view that can be read.")
    try:
        return ElementTree.fromstring(arch)
    except ElementTree.ParseError as e:
        raise ValidationError("This model has no form view that can be read.") from e


def _walk(
    node: ElementTree.Element, above: List[Any]
) -> Iterator[Tuple[ElementTree.Element, List[Any]]]:
    """Every button with the conditions that hide it or a parent. Not those
    inside a field: they belong to the lines, not to the record. Not the
    counters at the top either: they open a list and do nothing."""
    conditions = above + _conditions(node)
    if node.tag == "button":
        does = node.get("type") in ("object", "action") and node.get("name")
        if does and "oe_stat_button" not in (node.get("class") or ""):
            yield node, conditions
        return
    if node.tag == "field":
        return
    for child in node:
        yield from _walk(child, conditions)


def _conditions(node: ElementTree.Element) -> List[Any]:
    """What hides a node: an expression (17 and up), or before that the domain
    under ``invisible`` in ``attrs`` and the comma list in ``states``."""
    found: List[Any] = []
    text = node.get("invisible")
    if text:
        found.append(text.strip())
    attrs = node.get("attrs")
    if attrs:
        try:
            domain = ast.literal_eval(attrs.strip()).get("invisible")
        except (ValueError, SyntaxError, AttributeError):
            domain = attrs if "invisible" in attrs else None
        if domain:
            found.append(domain)
    states = node.get("states")
    if states:
        found.append([("state", "not in", [s.strip() for s in states.split(",")])])
    return found


def _names(condition: Any) -> List[str]:
    if isinstance(condition, list):
        return [
            leaf[0]
            for leaf in condition
            if isinstance(leaf, (list, tuple)) and len(leaf) == 3 and isinstance(leaf[0], str)
        ]
    try:
        tree = ast.parse(condition, mode="eval")
    except (SyntaxError, ValueError):
        return []
    return [node.id for node in ast.walk(tree) if isinstance(node, ast.Name)]


def _hidden(conditions: List[Any], values: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Whether one of the conditions hides it, and those that cannot be read."""
    unknown = []
    for condition in conditions:
        try:
            if _holds(condition, values):
                return True, []
        except (_Unknown, SyntaxError, ValueError, TypeError, RecursionError):
            unknown.append(str(condition)[:MAX_CONDITION])
    return False, unknown


def _holds(condition: Any, values: Dict[str, Any]) -> bool:
    if isinstance(condition, list):
        return _domain_holds(condition, values)
    return bool(_value(ast.parse(condition, mode="eval").body, values))


def _domain_holds(domain: List[Any], values: Dict[str, Any]) -> bool:
    """Odoo's prefix notation, read from the end: `&` where nothing is said."""
    stack: List[bool] = []
    for item in reversed(domain):
        if item == "!":
            stack.append(not stack.pop())
        elif item in ("&", "|"):
            left, right = stack.pop(), stack.pop()
            stack.append((left and right) if item == "&" else (left or right))
        elif isinstance(item, (list, tuple)) and len(item) == 3 and item[1] in _DOMAIN:
            stack.append(bool(_DOMAIN[item[1]](_field(item[0], values), item[2])))
        else:
            raise _Unknown
    return all(stack)


def _field(name: str, values: Dict[str, Any]) -> Any:
    if name not in values:
        raise _Unknown
    value = values[name]
    # A many2one reads as [id, name]; a condition compares the id.
    if isinstance(value, (list, tuple)) and len(value) == 2 and isinstance(value[1], str):
        return value[0]
    return value


def _value(node: ast.AST, values: Dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return _field(node.id, values)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [_value(item, values) for item in node.elts]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _value(node.operand, values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_value(node.operand, values)
    if isinstance(node, ast.BoolOp):
        return _bool_op(node, values)
    if isinstance(node, ast.Compare):
        left = _value(node.left, values)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _value(comparator, values)
            if not _COMPARE[type(op)](left, right):
                return False
            left = right
        return True
    raise _Unknown


def _bool_op(node: ast.BoolOp, values: Dict[str, Any]) -> bool:
    """`or` is true as soon as one part is, `and` false as soon as one is not,
    also when another part cannot be read."""
    decides = isinstance(node.op, ast.Or)
    unknown = False
    for part in node.values:
        try:
            if bool(_value(part, values)) is decides:
                return decides
        except _Unknown:
            unknown = True
    if unknown:
        raise _Unknown
    return not decides


def _label(node: ElementTree.Element) -> str:
    text = node.get("string") or " ".join("".join(node.itertext()).split())
    return text or node.get("title") or node.get("aria-label") or str(node.get("name"))


def _button(node: ElementTree.Element, unknown: List[str]) -> Dict[str, Any]:
    button: Dict[str, Any] = {"label": _label(node)}
    if node.get("type") == "object":
        button["method"] = node.get("name")
    else:
        button["opens_action"] = node.get("name")
    for key in ("context", "confirm"):
        text = node.get(key)
        if text and text != "{}":
            button[key] = text
    if unknown:
        button["hidden_when"] = " or ".join(unknown)
    return button


def _menu_actions(
    connection: OdooConnectionProtocol, model: str, record_id: int, toolbar: Optional[Any]
) -> List[Dict[str, Any]]:
    """The form's Action menu; for a server action the call that runs it."""
    items = toolbar.get("action") if isinstance(toolbar, dict) else None
    names = {a["id"]: a.get("name") for a in items or [] if isinstance(a, dict) and a.get("id")}
    if not names:
        return []
    try:
        rows = connection.search_read("ir.actions.server", [["id", "in", list(names)]], ["name"])
        runs = {row["id"] for row in rows}
    except Exception as e:  # only administrators may read them
        logger.debug("no server actions for %s: %s", model, e)
        runs = set()
    context = {"active_model": model, "active_id": record_id, "active_ids": [record_id]}
    server_action = {
        "model": "ir.actions.server",
        "method": "run",
        "kwargs": {"context": context},
    }
    return [
        {"label": name, **server_action, "ids": [action_id]}
        if action_id in runs
        else {"label": name, "opens_action": str(action_id)}
        for action_id, name in names.items()
    ]
