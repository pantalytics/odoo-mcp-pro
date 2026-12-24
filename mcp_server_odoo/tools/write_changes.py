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
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ._common import logger, run_blocking
from .not_saved import can_verify, not_saved

MAX_VALUE_CHARS = 120
"""A value longer than this is cut, so the answer stays small."""

MAX_CHANGES = 50
"""At most this many entries; the rest are counted, not listed."""

_SKIPPED_TYPES = {"binary", "image"}
"""Bytes are never read back: too large, and base64 says nothing to a reader."""

_MAGIC_FIELDS = {"id", "display_name", "__last_update"}


def _full_replace(value: Any) -> bool:
    """A link-list value whose result is known: ids, or one (6, 0, ids) command."""
    if not isinstance(value, (list, tuple)):
        return value is False
    if all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        return True
    return (
        len(value) == 1
        and isinstance(value[0], (list, tuple))
        and len(value[0]) == 3
        and value[0][0] == 6
    )


async def field_types(
    connection: Any, model: str, values: Dict[str, Any]
) -> Tuple[Dict[str, str], List[str], Dict[str, str]]:
    """The written fields to compare, with their type, and those that cannot be.

    Not compared: bytes (binary, image), a link list written with commands
    whose result is not the value given, and a computed field that is not
    stored (written through an inverse, e.g. a password: read back it says
    nothing about the write). The third part is what `not_saved` can judge,
    which includes most of the ones not compared.
    """
    try:
        info = await run_blocking(connection, connection.fields_get, model)
    except Exception as e:  # the diff is extra; it never fails the write
        logger.debug("write changes: no fields_get for %s: %s", model, e)
        return {}, [], {}
    if not isinstance(info, dict):
        return {}, [], {}
    types: Dict[str, str] = {}
    skipped: List[str] = []
    verify: Dict[str, str] = {}
    for name, value in values.items():
        meta = info.get(name)
        if name in _MAGIC_FIELDS or not isinstance(meta, dict):
            continue
        kind = str(meta.get("type") or "")
        if can_verify(kind, meta.get("store") is not False):
            verify[name] = kind
        if (
            kind in _SKIPPED_TYPES
            or meta.get("store") is False
            or (kind in ("one2many", "many2many") and not _full_replace(value))
        ):
            skipped.append(name)
        else:
            types[name] = kind
    return types, skipped, verify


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


@dataclass
class Snapshot:
    """What a write is compared against: the fields, and the rows before it."""

    types: Dict[str, str] = field(default_factory=dict)
    skipped: List[str] = field(default_factory=list)
    before: Optional[Dict[int, dict]] = None
    reason: str = ""  # why nothing is compared at all
    verify: Dict[str, str] = field(default_factory=dict)
    values: Dict[str, Any] = field(default_factory=dict)


def describe(
    found: Optional[Tuple[List[Dict[str, Any]], int]], skipped: Iterable[str] = ()
) -> Tuple[Dict[str, Any], str]:
    """The result keys and a sentence for the message, from `changes`."""
    skipped = list(skipped)
    not_compared = f" Not compared: {', '.join(skipped)}." if skipped else ""
    if found is None:
        return {}, not_compared
    entries, omitted = found
    extra: Dict[str, Any] = {"changes": entries}
    if omitted:
        extra["changes_omitted"] = omitted
    if not entries:
        which = "compared" if skipped else "written"
        return extra, f" None of the {which} fields changed value." + not_compared
    fields = sorted({e["field"] for e in entries})
    note = f" Changed: {', '.join(fields)}."
    if omitted:
        note += f" {omitted} more changes not listed."
    return extra, note + not_compared


async def snapshot(
    connection: Any,
    model: str,
    ids: List[int],
    values: Dict[str, Any],
    context: Optional[Dict[str, Any]] = None,
) -> Snapshot:
    """The rows before a write. A read in another context than the write's
    (company, language) could compare different values, so a write with a
    context is not compared."""
    if context is not None:
        return Snapshot(
            reason=" Changes were not compared (the write ran in a company or language context)."
        )
    types, skipped, verify = await field_types(connection, model, values)
    if not types and not verify:
        reason = f" Not compared: {', '.join(skipped)}." if skipped else ""
        return Snapshot(skipped=skipped, reason=reason)
    before = await read_rows(connection, model, ids, {**types, **verify})
    return Snapshot(types, skipped, before, verify=verify, values=values)


async def changes_since(
    connection: Any, model: str, ids: List[int], taken: Snapshot
) -> Tuple[Dict[str, Any], str]:
    """Read the rows again after the write and describe what moved."""
    if taken.reason:
        return {}, taken.reason
    if taken.before is None:
        return {}, ""
    after = await read_rows(connection, model, ids, {**taken.types, **taken.verify})
    lost = not_saved(taken.values, taken.before, after, taken.verify, ids)
    left = [name for name in taken.skipped if name not in lost]
    found = changes(taken.before, after, taken.types, ids) if taken.types else None
    extra, note = describe(found, left)
    if lost:
        extra["not_saved"] = lost
        note = (
            f" Not saved: {', '.join(lost)} (Odoo kept the old value; a setting or an app "
            f"may switch the field off, or Odoo computes it).{note}"
        )
    return extra, note
