"""Name every unknown field at once when Odoo refuses a read or a domain.

Odoo stops at the first bad name ("Invalid field 'product_uom' on model
'sale.order.line'"), so a call with three guessed names took three failed
calls to fix, and a client without resources (ChatGPT) had no way to see the
real names. After Odoo refuses, this checks every name the call used against
`fields_get` (cached on the connection) and says which ones the model does not
have, with the closest real names. It only runs on the failure path; a call
that works costs nothing extra.
"""

from __future__ import annotations

import difflib
from typing import Any, Callable, Iterable, List, Optional, Tuple

from ..error_handling import ValidationError
from ..exceptions import OdooExecutionError
from ._common import run_blocking

# Always readable, whether or not fields_get lists them.
_MAGIC_FIELDS = {"id", "display_name", "__last_update"}


def _fields_knowing(connection: Any, model: str, names: List[str]) -> Optional[dict]:
    """fields_get for `model`, asked again once when it lacks one of `names`.

    The answer is cached on the connection, and an app installed since (from
    Odoo, or through this server) can add fields to a model already cached.
    So a name the cache does not know is checked against a fresh answer before
    anything is refused. None when the field list cannot be read.
    """
    try:
        known = connection.fields_get(model)
        if isinstance(known, dict) and any(n not in known for n in names):
            forget = getattr(connection, "forget_fields", None)
            if callable(forget):
                forget(model)
                known = connection.fields_get(model)
    except Exception:
        return None
    if not isinstance(known, dict) or not known:
        return None
    return known


def domain_field_names(domain: Any) -> List[str]:
    """The field each domain leaf filters on (first segment of a dotted path)."""
    names: List[str] = []
    if not isinstance(domain, (list, tuple)):
        return names
    for leaf in domain:
        if isinstance(leaf, (list, tuple)) and len(leaf) == 3 and isinstance(leaf[0], str):
            names.append(leaf[0].split(".", 1)[0])
    return names


def unknown_fields_error(
    connection: Any, model: str, exc: Exception, names: Iterable[str]
) -> Optional[ValidationError]:
    """A ValidationError naming the fields `model` does not have, or None.

    None when `exc` is not Odoo refusing the call, when every name exists (the
    refusal was about something else, so Odoo's own message stands), or when
    the field list cannot be read.
    """
    if not isinstance(exc, OdooExecutionError) or connection is None:
        return None
    wanted = [n for n in dict.fromkeys(names) if n and n not in _MAGIC_FIELDS]
    if not wanted:
        return None
    known = _fields_knowing(connection, model, wanted)
    if known is None:
        return None
    unknown = [n for n in wanted if n not in known]
    if not unknown:
        return None
    parts = []
    for name in unknown:
        close = difflib.get_close_matches(name, list(known), n=3, cutoff=0.6)
        parts.append(f"{name} (did you mean {' or '.join(close)}?)" if close else name)
    return ValidationError(
        f"{model} has no field {', '.join(parts)}. Odoo said: {exc}. "
        f"To see the real field names, call method_execute with model='{model}', "
        "method='fields_get', kwargs={'attributes': ['string', 'type']}."
    )


async def unknown_fields_hint(
    connection: Any, model: str, exc: Exception, names: List[str]
) -> Optional[ValidationError]:
    """`unknown_fields_error` off the event loop, under the connection lock."""
    if connection is None or not names or not isinstance(exc, OdooExecutionError):
        return None
    return await run_blocking(connection, unknown_fields_error, connection, model, exc, names)


def _drop_unknown(
    connection: Any, model: str, items: List[Any], key: Callable[[Any], str], keep_one: bool
) -> Tuple[List[Any], List[str]]:
    skip = _MAGIC_FIELDS | {"__all__"}
    wanted = [n for n in dict.fromkeys(map(key, items)) if n and n not in skip]
    known = _fields_knowing(connection, model, wanted) if wanted else None
    unknown = [n for n in wanted if n not in known] if known else []
    if not unknown:
        return list(items), []
    warnings = []
    for name in unknown:
        close = difflib.get_close_matches(name, list(known), n=3, cutoff=0.6)
        hint = f" (did you mean {' or '.join(close)}?)" if close else ""
        warnings.append(f"Left out '{name}': {model} has no such field{hint}.")
    kept = [item for item in items if key(item) not in unknown]
    if keep_one and not kept:
        raise ValidationError(
            f"None of the fields asked for exist on {model}. {' '.join(warnings)} "
            f"To see the real field names, call method_execute with model='{model}', "
            "method='fields_get', kwargs={'attributes': ['string', 'type']}."
        )
    return kept, warnings


async def drop_unknown_fields(
    connection: Any,
    model: str,
    items: List[Any],
    key: Callable[[Any], str] = lambda name: name if isinstance(name, str) else "",
    keep_one: bool = True,
) -> Tuple[List[Any], List[str]]:
    """The items whose field `model` has, and a warning per field it does not have.

    For the field list of a read (#204): one remembered name from an older
    Odoo made the whole read fail. Now the read goes on without it, and the
    answer names what was left out with the closest real names. Filters are
    not checked here: a wrong name in a domain must not widen a search. When
    every item would go (and `keep_one`), refuses instead, since an empty
    field list means every field to Odoo. Everything is kept when the field
    list cannot be read.
    """
    if connection is None or not items:
        return list(items), []
    return await run_blocking(connection, _drop_unknown, connection, model, items, key, keep_one)


def _link_value_problem(name: str, info: dict, value: Any) -> Optional[str]:
    """Why Odoo would empty a link field given `value`, or None when it takes it.

    Odoo's many2one turns anything that is not an id (an int), false, or a dict
    into None, and still answers the write with success. A name, or the
    [id, "name"] pair that record_get hands out, cleared the field.
    """
    kind = info.get("type")
    target = info.get("relation") or "the linked model"
    if kind == "many2one":
        if value is None or value is False or isinstance(value, dict):
            return None
        if isinstance(value, int) and not isinstance(value, bool):
            return None
        if (
            isinstance(value, (list, tuple))
            and value
            and isinstance(value[0], int)
            and not isinstance(value[0], bool)
        ):
            return (
                f"Field '{name}' is a link to {target} and takes the record's id "
                f"({value[0]}), not the [id, name] pair"
            )
        return (
            f"Field '{name}' is a link to {target} and takes the record's id, "
            f"not {value!r}; find the id with record_search on {target}"
        )
    if kind in ("one2many", "many2many"):
        if value is None or value is False:
            return None
        if isinstance(value, (list, tuple)) and all(
            (isinstance(item, int) and not isinstance(item, bool))
            or (isinstance(item, (list, tuple)) and item and isinstance(item[0], int))
            for item in value
        ):
            return None
        return (
            f"Field '{name}' links to several {target} records and takes a list of their "
            f"ids, or of Odoo's commands such as [6, 0, [ids]], not {value!r}"
        )
    return None


def ignored_values_error(
    connection: Any,
    model: str,
    names: Iterable[str],
    values: Optional[List[dict]] = None,
) -> Optional[ValidationError]:
    """A ValidationError for values Odoo would not save on a create or write, or None.

    Odoo reports success and drops the value when the field is computed and
    read-only (`readonly` and not `store` in fields_get: no inverse to write
    through), and older Odoo does the same for an unknown field name. The
    caller would read the success as saved, so this refuses before the write.
    A link field given a name or an [id, name] pair is emptied the same way,
    so `values` (the dicts themselves) are checked for that too. It reads the
    same cached fields_get, and passes when it cannot be read.
    """
    if connection is None:
        return None
    wanted = [n for n in dict.fromkeys(names) if isinstance(n, str) and n]
    if not wanted:
        return None
    known = _fields_knowing(connection, model, wanted)
    if known is None:
        return None
    problems = []
    for name in wanted:
        info = known.get(name)
        if not isinstance(info, dict):
            close = difflib.get_close_matches(name, list(known), n=3, cutoff=0.6)
            hint = f" (did you mean {' or '.join(close)}?)" if close else ""
            problems.append(f"Unknown field '{name}' on {model}{hint}")
        elif info.get("readonly") and info.get("store") is False:
            problems.append(
                f"Field '{name}' is computed and read-only on {model}; the value would not be saved"
            )
    for vals in values or []:
        if not isinstance(vals, dict):
            continue
        for name, value in vals.items():
            info = known.get(name)
            problem = _link_value_problem(name, info, value) if isinstance(info, dict) else None
            if problem and problem not in problems:
                problems.append(problem)
    if not problems:
        return None
    return ValidationError(
        "; ".join(problems) + ". Nothing was written. Fix these values or leave the fields out, "
        f"or call method_execute with model='{model}', method='fields_get', "
        "kwargs={'attributes': ['string', 'type', 'readonly', 'store']} to see the fields."
    )


async def refuse_ignored_values(connection: Any, model: str, vals_list: List[dict]) -> None:
    """Raise `ignored_values_error` for the field names of every dict in vals_list."""
    names = [name for vals in vals_list if isinstance(vals, dict) for name in vals]
    if connection is None or not names:
        return
    error = await run_blocking(
        connection, ignored_values_error, connection, model, names, vals_list
    )
    if error is not None:
        raise error
