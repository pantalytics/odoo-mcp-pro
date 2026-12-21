"""What the write tools do to the values before Odoo sees them.

Dates and datetimes (#254): record_get hands out datetimes as ISO 8601 with
an offset ('2026-09-15T16:00:00+00:00'), and models write them back like that
or as '2026-12-17T17:00:00'. Odoo only takes 'YYYY-MM-DD HH:MM:SS' in UTC and
answers anything else with a server error. A value for a datetime field is
turned into that (an offset is converted to UTC, a value without one is taken
as UTC, which is what Odoo assumes too); a value for a date field may be an
ISO datetime and is cut to its date. A value that does not parse is left as
it is, so Odoo's own error comes back.

Properties (#255): Odoo replaces a properties field's whole value on write,
so writing only the changed keys cleared every other property. On an update
the current value is read and the given keys are merged into it, then the
full list of definitions goes back, the way Odoo's own web client writes it.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..error_handling import ValidationError
from ._common import run_blocking

_FRACTION_RE = re.compile(r"(\d{2}:\d{2}:\d{2})[.,]\d+")


def _parse_iso(value: Any) -> Optional[datetime]:
    """The datetime an ISO 8601 text names, or None for a date alone or no ISO text."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) <= 10:
        return None
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    # Odoo keeps whole seconds; Python 3.10 parses only 3 or 6 fraction digits.
    text = _FRACTION_RE.sub(r"\1", text)
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def as_odoo_datetime(value: Any) -> Any:
    """`value` as Odoo's UTC 'YYYY-MM-DD HH:MM:SS', or unchanged when it does not parse."""
    parsed = _parse_iso(value)
    if parsed is None:
        return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def as_odoo_date(value: Any) -> Any:
    """`value` cut to 'YYYY-MM-DD' when it is an ISO datetime, else unchanged."""
    parsed = _parse_iso(value)
    return value if parsed is None else parsed.date().isoformat()


def normalize_temporal(fields: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of `values` with date and datetime values in the form Odoo takes."""
    out = dict(values)
    for name, value in values.items():
        kind = (fields.get(name) or {}).get("type")
        if kind == "datetime":
            out[name] = as_odoo_datetime(value)
        elif kind == "date":
            out[name] = as_odoo_date(value)
    return out


def _fields_or_empty(connection: Any, model: str) -> Dict[str, Any]:
    try:
        fields = connection.fields_get(model)
    except Exception:
        return {}
    return fields if isinstance(fields, dict) else {}


async def prepare_values(connection: Any, model: str, vals_list: List[dict]) -> List[dict]:
    """`vals_list` with dates and datetimes converted, off the event loop.

    Reads the cached fields_get; when it cannot be read the values go as given.
    """
    if not any(isinstance(vals, dict) and vals for vals in vals_list):
        return vals_list
    fields = await run_blocking(connection, _fields_or_empty, connection, model)
    if not fields:
        return vals_list
    return [normalize_temporal(fields, v) if isinstance(v, dict) else v for v in vals_list]


def lang_context(context: Optional[Dict[str, Any]], lang: Optional[str]) -> Optional[dict]:
    """`context` with `lang` set, so translatable fields are written in that language."""
    if lang is None:
        return context
    if not isinstance(lang, str) or not lang.strip():
        raise ValidationError("lang must be a language code such as 'de_DE'")
    return {**(context or {}), "lang": lang.strip()}


def _given_properties(value: Any) -> Optional[Dict[str, Any]]:
    """{property name: new value} for a partial write, or None to send `value` as it is.

    Takes a dict of values, or the list of definitions record_get returns. A
    list that changes the definitions themselves (definition_changed or
    definition_deleted, as Odoo's web client sends) goes to Odoo untouched, and
    so does an empty value, which clears the field.
    """
    if isinstance(value, dict):
        return dict(value) or None
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, dict) and isinstance(item.get("name"), str) for item in value):
        return None
    if any(item.get("definition_changed") or item.get("definition_deleted") for item in value):
        return None
    return {item["name"]: item["value"] for item in value if "value" in item} or None


def _merge_one(model: str, record_id: int, name: str, current: Any, given: dict) -> list:
    definitions = [dict(item) for item in current or [] if isinstance(item, dict)]
    known = [item.get("name") for item in definitions]
    unknown = [key for key in given if key not in known]
    if unknown:
        listed = ", ".join(str(k) for k in known) or "none"
        raise ValidationError(
            f"{model} {record_id} has no property {', '.join(unknown)} in '{name}'. "
            f"Its properties: {listed}. Nothing was written."
        )
    for item in definitions:
        if item.get("name") in given:
            item["value"] = given[item["name"]]
    return definitions


async def merge_properties(
    connection: Any, model: str, ids: List[int], values: Dict[str, Any]
) -> Optional[Dict[int, Dict[str, Any]]]:
    """Per record id, the properties values to write so that other keys are kept.

    None when `values` has no partial properties value: the write goes as given.
    """
    fields = await run_blocking(connection, _fields_or_empty, connection, model)
    partial = {
        name: given
        for name, value in values.items()
        if (fields.get(name) or {}).get("type") == "properties"
        and (given := _given_properties(value)) is not None
    }
    if not partial:
        return None
    rows = await run_blocking(connection, connection.read, model, ids, list(partial))
    merged: Dict[int, Dict[str, Any]] = {}
    for row in rows or []:
        merged[row["id"]] = {
            name: _merge_one(model, row["id"], name, row.get(name), given)
            for name, given in partial.items()
        }
    return merged
