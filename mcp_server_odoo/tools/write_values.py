"""What the write tools do to the values before Odoo sees them.

Dates and datetimes (#254): record_get hands out datetimes as ISO 8601 with
an offset ('2026-09-15T16:00:00+00:00'), and models write them back like that
or as '2026-12-17T17:00:00'. Odoo only takes 'YYYY-MM-DD HH:MM:SS' in UTC and
answers anything else with a server error. A value for a datetime field is
turned into that (an offset is converted to UTC, a value without one is taken
as UTC, which is what Odoo assumes too); a value for a date field may be an
ISO datetime and is cut to its date. A value that does not parse is left as
it is, so Odoo's own error comes back.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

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
