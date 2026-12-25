"""How to finish a wizard this server does not complete by itself.

Odoo's own way is two public calls: create the wizard's record with the context
its action carries, then call the button. Naming those calls, with the buttons
the wizard has, beats a dead end; choosing one stays with the caller, because a
wrong choice on financial data is a silent wrong result.
"""

from __future__ import annotations

import ast
import json
from typing import Any, Dict, List

from ..connection_protocol import OdooConnectionProtocol
from .buttons import button_methods

MAX_CONTEXT = 1500


def wizard_route(
    connection: OdooConnectionProtocol, action: Dict[str, Any], model: str, ids: List[int]
) -> str:
    """The calls that finish the wizard, or "" when its buttons cannot be read."""
    wizard = action.get("res_model")
    buttons = button_methods(connection, wizard) if isinstance(wizard, str) else []
    if not buttons:
        return ""
    listed = ", ".join(f"{method} ({label})" for label, method in buttons[:8])
    context = json.dumps(_context(action, model, ids), default=str)
    where = f"with kwargs.context {context}" if len(context) <= MAX_CONTEXT else "with its context"
    if action.get("res_id"):
        return f"To finish it: call one of its buttons on {wizard} ids=[{action['res_id']}] {where}: {listed}. "
    return (
        f"To finish it: call create on {wizard} with kwargs.vals_list [{{...}}], then one of its "
        f"buttons on the new id, both {where}: {listed}. "
    )


def _context(action: Dict[str, Any], model: str, ids: List[int]) -> Dict[str, Any]:
    own = action.get("context")
    if isinstance(own, str):
        try:
            own = ast.literal_eval(own)
        except (ValueError, SyntaxError):
            own = {}
    context = dict(own) if isinstance(own, dict) else {}
    context.setdefault("active_model", model)
    if ids:
        context.setdefault("active_ids", ids)
        context.setdefault("active_id", ids[0])
    return context
