"""Generic ORM method tool: method_execute.

Calls a public Odoo method on a model or recordset, the same way Odoo's own
external API (`execute_kw`) does. Nothing is reimplemented; we pass the call
straight through to the live Odoo via the transport-agnostic `call_method`.

Odoo's own access rights are the only gate: the connected user must be allowed
to run the method, and Odoo's RPC layer already refuses private (leading
underscore) methods. We mirror that one rule with a clear error and otherwise
stay out of the way.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Union

from mcp.server.mcpserver import Context
from mcp.types import InputRequiredResult, ToolAnnotations
from pydantic import ValidationError as PydanticValidationError

from ..access_control import AccessControlError
from ..error_handling import ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..exceptions import OdooExecutionError
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..schemas import ExecuteMethodResult
from ._common import (
    _current_sub,
    logger,
    odoo_error_as_validation,
    run_blocking,
    validate_access,
)
from .input_required import answered_decision, ask_decision, client_can_answer
from .messaging import _is_response_encoding_error
from .method_args import _normalize_kwargs, refuse_empty_recordset
from .method_outcome import after_method, before_method
from .wizard_route import wizard_route
from .wizards import WizardHandler, followup_descriptor, get_handler

_ACTION_SHAPE_KEYS = ("view_mode", "views", "target", "res_id", "domain")


def _unsupported_cta() -> str:
    """How to tell the caller to get an unsupported wizard supported.

    Kept configurable so the open-source server stays vendor-neutral: the
    SaaS/admin layer sets MCP_UNSUPPORTED_WIZARD_CTA to its own support route
    (e.g. 'Contact Pantalytics support to request this action.'). Default is a
    neutral hint for self-hosters.
    """
    return os.getenv(
        "MCP_UNSUPPORTED_WIZARD_CTA",
        "This server does not handle this wizard; you can complete the action "
        "directly in Odoo, or ask whoever operates this MCP server to add support.",
    ).strip()


def _classify_result(value: Any) -> str:
    """Bucket a method return into value / records / action.

    - an Odoo action dict -> 'action'. The reliable signal is a string `type`
      starting with `ir.actions.`; we also accept a `res_model` paired with an
      action-shaped key (view_mode/views/target/...) for the rare typeless
      action. A plain result dict that merely happens to carry a `res_model`
      key is NOT treated as an action.
    - list of ints (record ids) -> 'records'
    - anything else (bool, number, string, None, plain dict) -> 'value'
    """
    if isinstance(value, dict):
        type_val = value.get("type")
        type_is_action = isinstance(type_val, str) and type_val.startswith("ir.actions.")
        res_model_action = "res_model" in value and any(k in value for k in _ACTION_SHAPE_KEYS)
        if type_is_action or res_model_action:
            return "action"
        return "value"
    if isinstance(value, list) and value and all(isinstance(v, int) for v in value):
        return "records"
    return "value"


def _is_wizard(action: Dict[str, Any]) -> bool:
    """True when the action opens a dialog that still asks for input.

    Odoo's convention: a method that needs a decision before it changes
    anything returns a window action with `target: 'new'` (a dialog). Any other
    action (a URL, a client tag such as 'reload', a report, or a window that
    shows the result) is returned *after* the method did its work.
    """
    type_val = action.get("type") or "ir.actions.act_window"
    return type_val == "ir.actions.act_window" and action.get("target") == "new"


class MethodsToolsMixin:
    """method_execute tool."""

    def _register_methods_tools(self):
        """Register the method_execute tool with the MCP server."""

        @self.tool(
            title="Execute Odoo Method (call a standard Odoo action)",
            annotations=ToolAnnotations(
                # A method can do anything from read-only to destructive; we cannot
                # know in advance, so we flag the cautious defaults.
                read_only_hint=False,
                destructive_hint=True,
                idempotent_hint=False,
                open_world_hint=True,
            ),
        )
        async def method_execute(
            model: str,
            method: str,
            ids: Optional[List[int]] = None,
            kwargs: Optional[Dict[str, Any]] = None,
            decision: Optional[Dict[str, Any]] = None,
            connection: Optional[str] = None,
            args: Optional[List[Any]] = None,
            ctx: Optional[Context] = None,  # injected by the SDK, never by the model
        ) -> Union[ExecuteMethodResult, InputRequiredResult]:
            """Call a public method on an Odoo model or recordset.

            For actions beyond create/read/update/delete: confirm a sales order,
            post an invoice, mark a lead lost, validate a delivery. Runs Odoo's
            own method unchanged.

            Some methods return a wizard (e.g. a delivery short on stock asks
            about a backorder). With the answer in `decision`, known wizards
            are completed. Without `decision`, the question goes to the user as a
            form when the client can show one; otherwise the wizard's fields come
            back as `followup`, to answer in `decision` on the next call.

            A chatter message posted this way does not report who was notified
            or whether the mail left.

            Args:
                method: e.g. 'action_confirm', 'action_post'. Names starting with
                    '_' are refused.
                ids: The recordset. Empty for an `@api.model` method.
                kwargs: Arguments by name, e.g. {"vals": {...}} for write.
                decision: Wizard answer, e.g. {"create_backorder": true}. Without
                    it the fields come back; any decision, even {}, completes. {}
                    accepts Odoo's defaults for an all-optional wizard.
                connection: Optional id of the Odoo connection to act on (hosted only).
                args: Always refused. No positional arguments: ids go in `ids`,
                    the rest in `kwargs`.

            Returns:
                The return value, classified as a plain value, record ids, an
                action (a wizard still needing a decision), or 'completed'.
            """
            result = await self._handle_execute_method_tool(
                model,
                method,
                ids,
                kwargs,
                decision=decision,
                connection_selector=connection,
                ctx=ctx,
                positional_args=args,
            )
            self._track_usage(_current_sub.get(), "method_execute")
            if isinstance(result, InputRequiredResult):
                return result
            return ExecuteMethodResult(**result)

    async def _handle_execute_method_tool(
        self,
        model: str,
        method: str,
        ids: Optional[List[int]] = None,
        kwargs: Optional[Dict[str, Any]] = None,
        decision: Optional[Dict[str, Any]] = None,
        connection_selector: Optional[str] = None,
        ctx: Optional[Context] = None,
        positional_args: Optional[List[Any]] = None,
    ) -> Union[Dict[str, Any], InputRequiredResult]:
        """Handle method_execute tool request."""
        try:
            refuse_empty_recordset(model, method, ids, kwargs, positional_args)
            if decision is None:
                # A retry of the form we asked for (input_required) carries the
                # answer here; it is the `decision` the caller would have passed.
                answer = answered_decision(ctx)
                if answer is not None and answer.decision is None:
                    verb = "declined" if answer.action == "decline" else "cancelled"
                    return {
                        "success": False,
                        "model": model,
                        "method": method,
                        "result_kind": "declined",
                        "result": None,
                        "action": None,
                        "followup": None,
                        "message": (
                            f"{model}.{method} was not completed: the user {verb} the "
                            f"wizard, so nothing was changed."
                        ),
                    }
                if answer is not None:
                    decision = answer.decision
            interactive = decision is None and client_can_answer(ctx)

            connection, access_controller, sub = await self._get_user_context(
                connection_selector, writes=True
            )
            with perf_logger.track_operation("tool_execute_method", model=model):
                if not method or not method.strip():
                    raise ValidationError("method is required")
                # Mirror Odoo's own public/private boundary: the RPC layer refuses
                # underscore methods, so reject them up front with a clear message.
                if method.startswith("_"):
                    raise ValidationError(
                        f"Cannot call private method '{method}'. Only public Odoo "
                        "methods are callable, the same as Odoo's external API."
                    )

                # Touching a model at all needs read access; everything beyond that
                # is enforced by Odoo when the method runs.
                await validate_access(connection, access_controller, model, "read")

                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                call_kwargs = _normalize_kwargs(method, kwargs or {})

                def check_and_call():
                    # In one go: with the lock let go in between, two calls at once
                    # both pass the check, and the second count empties the stock.
                    before = before_method(connection, model, method, ids, decision)
                    return before, connection.call_method(model, method, ids=ids, **call_kwargs)

                try:
                    before, value = await run_blocking(connection, check_and_call)
                except OdooExecutionError as e:
                    # Odoo encodes the return value after the method ran. A
                    # "Connection error" here invites a retry: a second post or
                    # payment (same failure message_post recovers from).
                    if not _is_response_encoding_error(e):
                        raise
                    raise ValidationError(
                        f"{model}.{method} ran in Odoo, but its return value could "
                        f"not be sent back. Do not call it again; read the "
                        f"record to check its new state."
                    ) from e

                kind = _classify_result(value)

                if kind == "action":
                    handler = get_handler(value)
                    if handler is not None:
                        # _drive_wizard issues further blocking RPC (handler.apply
                        # -> connection.*); run it off-loop under the same
                        # connection lock so the wizard completion can't block
                        # other tenants and can't race the transport.
                        return await run_blocking(
                            connection,
                            self._drive_wizard,
                            connection,
                            handler,
                            value,
                            decision,
                            model,
                            method,
                            ids or [],
                            interactive,
                        )
                after = await run_blocking(
                    connection, after_method, connection, model, method, ids or [], before
                )
                if kind == "action" and _is_wizard(value) and not after.moved:
                    # Known method, but it needs a follow-up wizard we have NOT
                    # validated. We refuse rather than guess: an un-vetted
                    # wizard completion against financial data is exactly where a
                    # silent wrong result hides.
                    route = await run_blocking(
                        connection, wizard_route, connection, value, model, ids or []
                    )
                    return {
                        "success": False,
                        "model": model,
                        "method": method,
                        "result_kind": "unsupported",
                        "result": None,
                        "action": value,
                        "followup": None,
                        "message": (
                            f"Not supported yet: {model}.{method} opens the Odoo "
                            f"'{value.get('res_model')}' wizard, which this server does not "
                            f"complete, so nothing was changed. {route}{_unsupported_cta()}"
                        ),
                    }

                if kind == "action":
                    # The method ran; the action is only what Odoo's UI would do
                    # next (open a URL, reload, show the record, or ask something
                    # else afterwards). Reporting "nothing was changed" here
                    # invites a retry of a module upgrade, a posting or a payment.
                    summary = (
                        f"{model}.{method} ran and returned an Odoo "
                        f"'{value.get('type') or 'ir.actions.act_window'}' action "
                        f"({value.get('res_model') or value.get('tag') or 'no model'}; what the "
                        f"Odoo UI would show next). The method ran; do not call it again."
                    )
                elif kind == "records":
                    summary = f"{model}.{method} returned {len(value)} record id(s)."
                else:
                    summary = f"{model}.{method} ran without an error."

                return {
                    "success": not after.failed,
                    "model": model,
                    "method": method,
                    "result_kind": kind,
                    "result": value,
                    "action": value if kind == "action" else None,
                    "followup": None,
                    "message": summary + after.note,
                }

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            raise odoo_error_as_validation(e, writes=True) from e
        except Exception as e:
            logger.error(f"Error in method_execute tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to execute {model}.{method}: {sanitized_msg}") from e

    def _drive_wizard(
        self,
        connection,
        handler: WizardHandler,
        action: Dict[str, Any],
        decision: Optional[Dict[str, Any]],
        model: str,
        method: str,
        ids: List[int],
        interactive: bool = False,
    ) -> Union[Dict[str, Any], InputRequiredResult]:
        """Two-step follow-up for a known wizard, stateless by design.

        The MCP 2026-07-28 shape (SEP-2322): a first call with no answer returns
        what to fill in; the caller re-issues the SAME call with the answer.
        Any replica can serve either call, so this works on stateless HTTP and
        survives blue-green deploys. With `interactive` (the client speaks
        2026-07-28 and can show a form) the question goes out as the protocol's
        own `InputRequiredResult`, and the answer comes back as `decision`
        through `input_required.answered_decision`; otherwise it is our
        `followup` dict and the caller re-calls with `decision` by hand.

        The discover-vs-complete signal is *presence*, not truthiness:
        - `decision is None`  -> discover (return the fields to fill).
        - `decision is not None` (including `{}`) -> complete. `{}` means
          "accept all defaults", which is the only way to finish an all-optional
          wizard like register-payment. This matches the spec: re-issuing with
          inputResponses (even empty) completes the call.
        """
        data: Optional[Dict[str, Any]] = None

        if decision is not None:
            unknown = sorted(set(decision) - set(handler.schema.model_fields))
            if unknown:
                allowed = ", ".join(handler.schema.model_fields) or "none, pass decision={}"
                raise ValidationError(
                    f"Unknown decision field(s) for {handler.res_model}: "
                    f"{', '.join(unknown)}. Allowed: {allowed}. Nothing was changed."
                )
            try:
                data = handler.schema(**decision).model_dump()
            except PydanticValidationError as e:
                problems = "; ".join(
                    f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
                    for err in e.errors()
                )
                raise ValidationError(
                    f"Invalid decision for {handler.res_model}: {problems}. Nothing was changed."
                ) from None
            except Exception as e:
                raise ValidationError(f"Invalid decision for {handler.res_model}: {e}") from e

        if data is not None:
            completion = handler.apply(connection, action, data, model, ids)
            comp_result = completion.get("result")
            via = f"(via {handler.res_model}.{completion.get('completion_method')})"
            # The completion can return ANOTHER action. Two cases:
            #  - a further KNOWN wizard -> genuinely needs another decision.
            #  - a plain window/navigation action (e.g. open the created
            #    account.payment) -> the wizard DID complete; that action is just
            #    Odoo navigating to the result. Report 'completed', not "review
            #    in Odoo" (which wrongly read as not-done for a paid invoice).
            if isinstance(comp_result, dict) and _classify_result(comp_result) == "action":
                next_handler = get_handler(comp_result)
                if next_handler is not None:
                    # Not asked as a form on purpose: the retry re-runs the
                    # method, which hands back the FIRST wizard, so an answer to
                    # the second would be applied to the wrong one. The dict
                    # says another decision is needed and leaves it there.
                    res_model = comp_result.get("res_model")
                    return {
                        "success": True,
                        "model": model,
                        "method": method,
                        "result_kind": "action",
                        "result": None,
                        "action": comp_result,
                        "followup": followup_descriptor(next_handler),
                        "message": (
                            f"{model}.{method} -> {completion.get('message')} but Odoo "
                            f"returned a further wizard ({res_model}); another decision "
                            f"is needed."
                        ),
                    }
                return {
                    "success": True,
                    "model": model,
                    "method": method,
                    "result_kind": "completed",
                    "result": comp_result,
                    "action": action,
                    "followup": None,
                    "message": (
                        f"{model}.{method} -> {completion.get('message')} {via} "
                        + (
                            f"Odoo also opened '{comp_result.get('res_model')}', which is not "
                            "answered."
                            if _is_wizard(comp_result)
                            else "Odoo returned a navigation action to the resulting record."
                        )
                    ),
                }
            return {
                "success": True,
                "model": model,
                "method": method,
                "result_kind": "completed",
                "result": comp_result,
                "action": action,
                "followup": None,
                "message": f"{model}.{method} -> {completion.get('message')} {via}",
            }

        # Discover: ask the client outright, or return the fields to fill
        # (re-call with `decision` to complete).
        if interactive:
            return ask_decision(handler)
        return {
            "success": True,
            "model": model,
            "method": method,
            "result_kind": "action",
            "result": None,
            "action": action,
            "followup": followup_descriptor(handler),
            "message": (
                f"{model}.{method} needs input: {handler.prompt} "
                "Re-call with decision={...} (use decision={} to accept all defaults)."
            ),
        }
