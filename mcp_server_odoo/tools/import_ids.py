"""External ids in an import: no two rows share one, and what each row did.

Odoo's ``load`` looks a row up by its external id and overwrites the record it
finds, also the one an earlier row of the same file just made. Two customers
with one id became one customer, and the answer counted two. It also does not
say which rows it created and which it updated; the ids known beforehand do.
"""

from __future__ import annotations

from typing import Dict, List, Optional

from ..connection_protocol import OdooConnectionProtocol
from ..error_handling import ValidationError
from ._common import logger

ID_FIELDS = ("id", ".id")
"""Odoo's column names for the external id and the database id."""

MAX_NAMED = 10


def refuse_repeated_ids(fields: List[str], data: List[List[str]]) -> None:
    """A row without an id is a new record, or a further line of the one above."""
    for column in ID_FIELDS:
        if column not in fields:
            continue
        index = fields.index(column)
        rows: Dict[str, List[int]] = {}
        for number, row in enumerate(data):
            if row[index].strip():
                rows.setdefault(row[index].strip(), []).append(number)
        repeated = {value: seen for value, seen in rows.items() if len(seen) > 1}
        if not repeated:
            continue
        named = "; ".join(
            f"'{value}' in rows {', '.join(map(str, seen))}"
            for value, seen in list(repeated.items())[:MAX_NAMED]
        )
        more = f" and {len(repeated) - MAX_NAMED} more" if len(repeated) > MAX_NAMED else ""
        raise ValidationError(
            f"Rows share the same {column}: {named}{more}. Odoo would overwrite the first row "
            "with the next. Nothing was imported. Give each record its own id. (Rows count from 0.)"
        )


def known_ids(
    connection: OdooConnectionProtocol, model: str, fields: List[str], data: List[List[str]]
) -> Optional[int]:
    """How many of the rows' external ids exist already; None when unreadable."""
    if "id" not in fields:
        return 0
    index = fields.index("id")
    asked = {
        value if "." in value else f"__import__.{value}"
        for value in (row[index].strip() for row in data)
        if value
    }
    if not asked:
        return 0
    names = sorted({value.split(".", 1)[1] for value in asked})
    try:
        rows = connection.search_read(
            "ir.model.data", [["model", "=", model], ["name", "in", names]], ["module", "name"]
        )
        return len({f"{row['module']}.{row['name']}" for row in rows} & asked)
    except Exception as e:
        logger.debug("import: cannot read external ids: %s", e)
        return None


def imported_sentence(model: str, count: int, fields: List[str], known: Optional[int]) -> str:
    """`Imported 200 res.partner record(s): 150 created, 50 updated`."""
    if ".id" in fields or known is None:
        return f"Imported {count} {model} record(s) (created or updated: Odoo does not say which)"
    updated = min(known, count)
    if not updated:
        return f"Successfully created {count} {model} record(s)"
    return f"Imported {count} {model} record(s): {count - updated} created, {updated} updated"
