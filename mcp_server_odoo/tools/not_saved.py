"""Which written fields did not get the value they were given.

Odoo answers a write with success when a field quietly kept its old value: a
price list on a customer while price lists are switched off, a computed field
whose setter does nothing, a link command that had no effect. Said only when
sure: the value now is not the one asked for *and* is what it was before. A
value Odoo turned into another one is in the list of changes instead.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

LINKS = ("one2many", "many2many")
_NUMBERS = ("integer", "float", "monetary")
_PLAIN = ("many2one", "selection", "boolean", "date", "datetime", *_NUMBERS)

_ROUNDING = 0.01
"""Odoo rounds to the field's own digits; closer than this is the same."""


def can_verify(kind: str, stored: bool) -> bool:
    """Text only when stored: a password field reads back empty by design."""
    return kind in _PLAIN or kind in LINKS or (stored and kind in ("char", "text"))


def not_saved(
    values: Dict[str, Any],
    before: Optional[Dict[int, dict]],
    after: Optional[Dict[int, dict]],
    kinds: Dict[str, str],
    ids: Iterable[int],
) -> List[str]:
    """The names of the fields that kept their old value on every record read."""
    names = []
    for name, kind in kinds.items():
        seen = [
            (before[i][name], after[i][name])
            for i in ids
            if before and after and name in before.get(i, {}) and name in after.get(i, {})
        ]
        if seen and all(old == new and not _has(new, values[name], kind) for old, new in seen):
            names.append(name)
    return names


def _has(now: Any, asked: Any, kind: str) -> bool:
    """True when `now` is what was asked for, or when that cannot be said."""
    if kind in LINKS:
        return _links_hold(now, asked)
    if kind == "many2one":
        current = now[0] if isinstance(now, (list, tuple)) and now else now
        return not isinstance(asked, (int, bool, type(None))) or (current or 0) == (asked or 0)
    if kind == "boolean":
        return bool(now) == bool(asked)
    if kind in _NUMBERS:
        try:
            return abs(float(now or 0) - float(asked or 0)) < _ROUNDING
        except (TypeError, ValueError):
            return True
    current, wanted = _text(now), _text(asked)
    if kind in ("date", "datetime"):
        # Odoo reads the date back alone, or with another separator
        shortest = min(len(current), len(wanted), 16)
        if bool(current) != bool(wanted):
            return False
        return current[:shortest].replace("T", " ") == wanted[:shortest].replace("T", " ")
    return current == wanted


def _text(value: Any) -> str:
    return "" if value in (None, False) else str(value).strip()


def _links_hold(now: Any, asked: Any) -> bool:
    """False only when a record that had to go is still there. One that was added
    and is not in the list may be archived, or not this user's to see: Odoo
    leaves both out when it reads a list."""
    if not isinstance(now, list):
        return True
    if asked == [] or (asked and not isinstance(asked, (list, tuple))):
        return True  # [] is no command at all, False empties
    stays, gone = _expected(asked or [[6, 0, []]])
    ids = set(now)
    return not (gone & ids) and (stays is None or ids <= stays)


def _expected(asked: Iterable[Any]) -> tuple[Optional[Set[int]], Set[int]]:
    """What a list of ids or link commands promises: the only ids that may stay
    (None: any), and the ids that go."""
    asked = list(asked)
    if all(isinstance(v, int) and not isinstance(v, bool) for v in asked):
        return set(asked), set()
    commands = [c for c in asked if isinstance(c, (list, tuple)) and c]
    if len(commands) == 1 and commands[0][0] == 6 and len(commands[0]) > 2:
        return set(commands[0][2] or []), set()
    gone: Set[int] = set()
    for command in commands:
        if len(command) > 1 and command[0] in (2, 3):
            gone.add(command[1])
        elif len(command) > 1 and command[0] == 4:
            gone.discard(command[1])
    return None, gone


def update_sentence(what: str, values: Dict[str, Any], extra: Dict[str, Any]) -> tuple[bool, str]:
    """Whether anything was saved, and the first sentence of the answer."""
    lost = set(extra.get("not_saved") or [])
    if lost and lost >= set(values):
        return False, f"Nothing was saved on {what}."
    return True, f"Successfully updated {what}."
