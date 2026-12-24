# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Shared module-level constants and helpers for the tools package."""

from __future__ import annotations

import ast
import asyncio
import contextvars
import json
import re
from typing import Annotated, Any, Callable, Optional, TypeVar
from weakref import WeakKeyDictionary

from pydantic import Field, WithJsonSchema

from ..error_handling import ValidationError
from ..exceptions import UNREACHABLE_PREFIX, OdooConnectionError, OdooExecutionError
from ..logging_config import get_logger

logger = get_logger("mcp_server_odoo.tools")

MAX_BULK_SIZE = 1000  # Maximum records per bulk operation
MAX_BINARY_SIZE_BYTES = 25 * 1024 * 1024  # binary_field_set upload cap
MAX_CONCURRENT_BINARY_UPLOADS = 3  # parallel binary_field_set calls; higher OOMs the server
_BINARY_UPLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_BINARY_UPLOADS)
_AVATAR_FIELD_RE = re.compile(r"^avatar_(128|256|512|1024|1920)$")

# ContextVar to pass the current user's sub from _get_user_context to the wrapper
_current_sub: contextvars.ContextVar[str] = contextvars.ContextVar("_current_sub", default="stdio")

# Tool inputs with one concrete type in the advertised schema.
#
# An untyped input (`Any`, schema `{}`) or a union makes Microsoft Copilot
# Studio drop or truncate it: it maps every input to one Power Fx type
# (learn.microsoft.com/microsoft-copilot-studio/mcp-troubleshooting). Its
# agents then searched without a domain (odoo-mcp-pro-admin#661). The schema
# below is what clients see; validation still takes Any, so a client that
# sends a real list keeps working, and parse_domain / parse_fields read both.
# Optional by leaving `required`, not by `"default": null`, which contradicts
# the one type.
_NO_NULL_DEFAULT = Field(json_schema_extra=lambda schema: schema.pop("default", None))
DomainArg = Annotated[
    Optional[Any],
    WithJsonSchema(
        {
            "type": "string",
            "description": (
                "Odoo domain as JSON text: a list of conditions, e.g. "
                '[["is_company", "=", true], ["name", "ilike", "acme"]]. '
                "Any Odoo operator works, and '|', '&' and '!' go in the list "
                'as strings: ["|", ["state", "=", "sale"], ["state", "=", "done"]]. '
                "Without it, all records."
            ),
        }
    ),
    _NO_NULL_DEFAULT,
]
FieldsArg = Annotated[
    Optional[Any],
    WithJsonSchema(
        {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                'Field names, e.g. ["name", "email"]. ["__all__"] returns every '
                "field. Without it, a smart selection of common fields."
            ),
        }
    ),
    _NO_NULL_DEFAULT,
]

T = TypeVar("T")

# Per-connection locks for off-loop RPC.
#
# Every blocking Odoo network call in the tool handlers runs via `run_blocking`
# below, which hands the call to a worker thread with `asyncio.to_thread` so a
# slow tenant no longer blocks the single event loop (and therefore every other
# tenant). The underlying transports are NOT safe for concurrent use of the
# SAME connection object, though: the XML-RPC backend reuses one
# `xmlrpc.client.ServerProxy` (a single persistent socket) and the JSON/2
# backend reuses one `curl_cffi.Session` plus an unlocked field cache. Two
# threads hitting the same connection at once would interleave request/response
# framing and corrupt results.
#
# We serialize per connection with an asyncio.Lock, NOT a global lock. The lock
# is keyed on the connection object, so concurrent calls for the *same* user
# (who share one cached connection) take turns, while different tenants hold
# different connections and run in parallel. This removes head-of-line blocking
# across tenants — the whole point of task #759 — without introducing a new
# cross-tenant bottleneck.
#
# A wrapper that is new on every call (the admin's per-call tracking proxy)
# would get a lock of its own each time and serialize nothing. Such a wrapper
# answers `transport_owner` with the object that owns the transport; the lock
# is keyed on that. Both connection classes answer `transport_owner` with
# themselves, so a wrapper that forwards unknown attributes gets it for free.
#
# A WeakKeyDictionary lets the lock disappear when the connection is evicted/
# garbage-collected, so nothing leaks as tenants come and go.
_connection_locks: "WeakKeyDictionary[Any, asyncio.Lock]" = WeakKeyDictionary()


def _lock_for(connection: Any) -> asyncio.Lock:
    """Return the asyncio.Lock guarding a single connection's transport.

    Lazily created and cached per connection object. asyncio.Lock binds to the
    running loop on first use, which is exactly the loop the tool handlers run
    on, so creating it here (inside an async handler) is safe.
    """
    owner = getattr(connection, "transport_owner", connection)
    lock = _connection_locks.get(owner)
    if lock is None:
        lock = asyncio.Lock()
        _connection_locks[owner] = lock
    return lock


async def run_blocking(connection: Any, func: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run a blocking Odoo network call off the event loop.

    Wraps `asyncio.to_thread(func, *args, **kwargs)` and holds the
    per-connection lock for the duration, so the transport is never touched by
    two threads at once. `func` is typically a bound connection method
    (`connection.search`, `connection.read`, `connection.call_method`, ...).
    """
    async with _lock_for(connection):
        return await asyncio.to_thread(func, *args, **kwargs)


def parse_domain(domain: Any) -> list:
    """Accept a domain as a list, a JSON string or a Python-style string."""
    if domain is None:
        return []
    if not isinstance(domain, str):
        return domain

    try:
        parsed = json.loads(domain)
    except json.JSONDecodeError:
        # Python-style domain: single quotes and True/False. Parsed as a
        # literal, so a value like "O'Brien" or "True Value Inc" survives.
        try:
            parsed = ast.literal_eval(domain)
        except (ValueError, SyntaxError) as e:
            raise ValidationError(
                f"Invalid domain: {domain[:100]}. Expected a list of conditions, "
                f'e.g. [["is_company", "=", true], ["name", "ilike", "acme"]].'
            ) from e

    if not isinstance(parsed, list):
        raise ValidationError(f"Domain must be a list, got {type(parsed).__name__}")
    return parsed


def parse_fields(fields: Any) -> Any:
    """Accept a field list as a list, a JSON array string or "a, b, c".

    None stays None (smart defaults). A bare name is a one-field list.
    """
    if fields is None or not isinstance(fields, str):
        return fields
    text = fields.strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError) as e:
                raise ValidationError(
                    f"Invalid fields parameter. Expected a list of field names, got: {fields[:100]}"
                ) from e
        if not isinstance(parsed, list):
            raise ValidationError(f"Fields must be a list, got {type(parsed).__name__}")
        return parsed
    names = [name.strip().strip("'\"") for name in text.split(",")]
    return [name for name in names if name] or None


def odoo_error_as_validation(exc: OdooConnectionError, *, writes: bool = False) -> ValidationError:
    """Turn a connection-layer failure into the right user-facing error.

    An OdooExecutionError is a fault Odoo returned (bad field, missing method,
    denied permission), so surface its own message. A bare OdooConnectionError
    is a real transport failure and keeps the "Connection error" label.

    For a write (`writes=True`), a transport failure says nothing about
    whether Odoo applied it: a timeout, a 502 or a dropped socket can all come
    after the commit. "Connection error" reads as "retry", which posts or pays
    twice, so a write says the outcome is unknown instead. A refused
    connection gets the same cautious wording; checking first costs one read.
    """
    if isinstance(exc, OdooExecutionError):
        return ValidationError(str(exc))
    message = str(exc)
    never_sent = False
    if message.startswith(UNREACHABLE_PREFIX):
        message = message[len(UNREACHABLE_PREFIX) :]
        # A refused connection or an unknown host: the request never left.
        never_sent = "(the connection was refused)" in message or "was not found)" in message
    if writes and not never_sent:
        return ValidationError(
            f"Outcome unknown: {message.rstrip('.')}. Odoo may have applied the change. Read the "
            f"record to check before retrying."
        )
    if writes:
        message += " Nothing was written."
    return ValidationError(f"Connection error: {message}")


async def validate_access(
    connection: Any, access_controller: Any, model: str, operation: str
) -> None:
    """Run a model access check off the event loop.

    On a cache miss the access controller probes the customer's Odoo over the
    network (one check_access_rights call per CRUD operation), so it must run
    via `run_blocking` like every other Odoo call. Running it inline froze the
    whole event loop for up to 4x the RPC timeout when a customer's Odoo hung
    (2026-08-10 incident), and bypassed the per-connection transport lock.

    Raises AccessControlError if access is denied, OdooTimeoutError if the
    customer's Odoo does not answer.
    """
    await run_blocking(connection, access_controller.validate_model_access, model, operation)
