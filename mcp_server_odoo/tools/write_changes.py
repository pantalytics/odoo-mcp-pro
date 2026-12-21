# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""What a write changed, for record_update and records_update (#256).

A write that Odoo answers with success did not always do what was asked: a
computed field kept its value, an onchange or override set something else.
The written fields are read once before and once after the write, and the
answer lists the fields whose value moved, old and new, kept short.

Not for method_execute: what a method touched cannot be found reliably.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ._common import logger, run_blocking

MAX_VALUE_CHARS = 120
"""A value longer than this is cut, so the answer stays small."""

MAX_CHANGES = 50
"""At most this many entries; the rest are counted, not listed."""

_SKIPPED_TYPES = {"binary", "image"}
"""Bytes are never read back: too large, and base64 says nothing to a reader."""

_MAGIC_FIELDS = {"id", "display_name", "__last_update"}


async def field_types(connection: Any, model: str, values: Dict[str, Any]) -> Dict[str, str]:
    """The written fields worth reading back, with their type. Empty when unknown."""
    try:
        info = await run_blocking(connection, connection.fields_get, model)
    except Exception as e:  # the diff is extra; it never fails the write
        logger.debug("write changes: no fields_get for %s: %s", model, e)
        return {}
    if not isinstance(info, dict):
        return {}
    types: Dict[str, str] = {}
    for name in values:
        meta = info.get(name)
        if name in _MAGIC_FIELDS or not isinstance(meta, dict):
            continue
        kind = str(meta.get("type") or "")
        if kind not in _SKIPPED_TYPES:
            types[name] = kind
    return types


async def read_rows(
    connection: Any, model: str, ids: List[int], types: Dict[str, str]
) -> Optional[Dict[int, dict]]:
    """The fields in `types` of `ids`, by id. None when they cannot be read."""
    if not types or not ids:
        return None
    try:
        rows = await run_blocking(connection, connection.read, model, list(ids), list(types))
    except Exception as e:
        logger.debug("write changes: cannot read %s: %s", model, e)
        return None
    return rows_by_id(rows)


def rows_by_id(rows: Any) -> Optional[Dict[int, dict]]:
    """Rows as Odoo's read returns them, keyed by id. None for anything else."""
    if not isinstance(rows, list):
        return None
    out = {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)}
    return out or None


def _short(value: Any) -> Any:
    """A value as it goes in the answer: as is when short, else cut text."""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
        if len(text) <= MAX_VALUE_CHARS:
            return value
    if len(text) <= MAX_VALUE_CHARS:
        return text
    return text[: MAX_VALUE_CHARS - 3] + "..."


def _html_length(value: Any) -> int:
    return len(value) if isinstance(value, str) else 0


def changes(
    before: Optional[Dict[int, dict]],
    after: Optional[Dict[int, dict]],
    types: Dict[str, str],
    ids: Iterable[int],
) -> Optional[Tuple[List[Dict[str, Any]], int]]:
    """Per record, per field: old and new, for the fields that moved.

    None when there is nothing to compare (a read failed, no field to read).
    Otherwise the entries, at most ``MAX_CHANGES``, and how many were left out.
    """
    if before is None or after is None:
        return None
    entries: List[Dict[str, Any]] = []
    for rid in ids:
        old_row, new_row = before.get(rid), after.get(rid)
        if old_row is None or new_row is None:
            continue
        for name, kind in types.items():
            if name not in old_row or name not in new_row:
                continue
            old, new = old_row[name], new_row[name]
            if old == new:
                continue
            if kind == "html":
                entries.append(
                    {
                        "id": rid,
                        "field": name,
                        "summary": f"changed ({_html_length(new)} characters)",
                    }
                )
            else:
                entries.append({"id": rid, "field": name, "old": _short(old), "new": _short(new)})
    return entries[:MAX_CHANGES], max(0, len(entries) - MAX_CHANGES)


def describe(found: Optional[Tuple[List[Dict[str, Any]], int]]) -> Tuple[Dict[str, Any], str]:
    """The result keys and a sentence for the message, from `changes`."""
    if found is None:
        return {}, ""
    entries, omitted = found
    extra: Dict[str, Any] = {"changes": entries}
    if omitted:
        extra["changes_omitted"] = omitted
    if not entries:
        return extra, " None of the written fields changed value."
    fields = sorted({e["field"] for e in entries})
    note = f" Changed: {', '.join(fields)}."
    if omitted:
        note += f" {omitted} more changes not listed."
    return extra, note


async def snapshot(
    connection: Any, model: str, ids: List[int], values: Dict[str, Any]
) -> Tuple[Dict[str, str], Optional[Dict[int, dict]]]:
    """The field types and the rows before a write."""
    types = await field_types(connection, model, values)
    return types, await read_rows(connection, model, ids, types)


async def changes_since(
    connection: Any,
    model: str,
    ids: List[int],
    taken: Tuple[Dict[str, str], Optional[Dict[int, dict]]],
) -> Tuple[Dict[str, Any], str]:
    """Read the rows again after the write and describe what moved."""
    types, before = taken
    if before is None:
        return {}, ""
    after = await read_rows(connection, model, ids, types)
    return describe(changes(before, after, types, ids))
