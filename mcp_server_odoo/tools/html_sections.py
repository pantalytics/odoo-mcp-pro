# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Patching an html field's text: append, replace a passage, replace a section (#257).

Pure functions over the stored HTML, stdlib only. Each either returns the new
HTML or raises ``ValidationError`` saying why it will not guess.

A section is the content after a heading (h1 to h6) up to the next heading
of the same or a higher level in the same element, or the end of that
element. A heading nested deeper (inside a div of the section) belongs to
the section. Cutting only there keeps the tags around the section balanced.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import List, Optional, Tuple

from ..error_handling import ValidationError

_HEADING = re.compile(r"^h([1-6])$")
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
_BREAKS = {"br", "p", "div", "li", "ul", "ol", "table", "tr", "td", "th", "blockquote", "hr"}
"""Tags that separate words inside a heading: <h2>Plan<br>2027</h2> is "Plan 2027"."""


def _norm(text: str) -> str:
    return " ".join(text.translate(_ZERO_WIDTH).split()).casefold()


class _Heading:
    def __init__(self, level: int, depth: int, start: int):
        self.level = level
        self.depth = depth
        self.start = start
        self.end = start  # offset just after </hN>
        self.text: List[str] = []
        self.section_end: Optional[int] = None


class _Outline(HTMLParser):
    """Every heading with its offsets and where its section ends."""

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.html = html
        self._line_starts = [0] + [m.end() for m in re.finditer("\n", html)]
        self.stack: List[str] = []
        self.headings: List[_Heading] = []
        self._open: Optional[_Heading] = None
        self._depth_open: List[_Heading] = []  # headings whose section is still open
        self.feed(html)
        self.close()
        for h in self._depth_open:
            h.section_end = len(html)

    def _offset(self) -> int:
        line, col = self.getpos()
        return self._line_starts[line - 1] + col

    def _end_sections(self, at: int, depth: int, level: Optional[int] = None) -> None:
        """Close the open sections at `depth` (or deeper) a heading or end tag ends."""
        still = []
        for h in self._depth_open:
            ends = h.depth > depth or (h.depth == depth and level is not None and level <= h.level)
            if ends:
                h.section_end = at
            else:
                still.append(h)
        self._depth_open = still

    def handle_starttag(self, tag, attrs):
        start = self._offset()
        if self._open is not None and tag in _BREAKS:
            self._open.text.append(" ")
        match = _HEADING.match(tag)
        if match and self._open is None:
            level = int(match.group(1))
            depth = len(self.stack)
            self._end_sections(start, depth, level)
            self._open = _Heading(level, depth, start)
            self.headings.append(self._open)
        if tag not in _VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        if self._open is not None and tag in _BREAKS:
            self._open.text.append(" ")
        start = self._offset()
        end = self.html.find(">", start) + 1 or len(self.html)
        while self.stack:
            if self.stack.pop() == tag:
                break
        if self._open is not None and _HEADING.match(tag) and len(self.stack) == self._open.depth:
            self._open.end = end
            self._depth_open.append(self._open)
            self._open = None
            return
        # The element holding a section closed: the section stops before it.
        self._end_sections(start, len(self.stack))

    def handle_data(self, data):
        if self._open is not None:
            self._open.text.append(data)


def append(current: str, html: str) -> str:
    """`html` after what is there."""
    return current + html


def replace_text(current: str, find: str, html: str) -> str:
    """The one occurrence of `find` replaced by `html`; refused for none or several."""
    if not find:
        raise ValidationError("`find` must be the exact passage to replace")
    count = current.count(find)
    if count != 1:
        where = "does not occur" if count == 0 else f"occurs {count} times"
        raise ValidationError(
            f"The passage {where} in the field's HTML; it must occur exactly once. "
            "Read the field with record_get and copy a longer, exact passage "
            "(the stored HTML, tags included)."
        )
    return current.replace(find, html, 1)


def headings(current: str) -> List[Tuple[int, str]]:
    """(level, text) of every heading, for a refusal that lists them."""
    return [
        (h.level, " ".join("".join(h.text).translate(_ZERO_WIDTH).split()))
        for h in _Outline(current).headings
    ]


def replace_section(current: str, heading: str, html: str) -> Tuple[str, int, int]:
    """The content under the heading whose text is `heading`, replaced by `html`.

    Returns the new HTML and the old and new length of the section. The heading
    itself stays. Matching ignores case and runs of whitespace.
    """
    if not heading or not heading.strip():
        raise ValidationError("`heading` must be the text of the heading")
    outline = _Outline(current)
    found = [h for h in outline.headings if _norm("".join(h.text)) == _norm(heading)]
    if len(found) != 1:
        listed = "; ".join(f"h{lvl} {text!r}" for lvl, text in headings(current)) or "none"
        what = "No heading has" if not found else f"{len(found)} headings have"
        raise ValidationError(
            f"{what} the text {heading!r}; it must match exactly one. Headings: {listed}"
        )
    h = found[0]
    end = h.section_end if h.section_end is not None else len(current)
    old_len = end - h.end
    return current[: h.end] + html + current[end:], old_len, len(html)
