"""Repair a chatter body whose markup arrived HTML-escaped (message_post)."""

from __future__ import annotations

import html
import re
from typing import Tuple

# Callers keep handing us a body whose markup is already HTML-escaped
# ("&lt;p&gt;Hi&lt;/p&gt;"). We pass body_is_html=True, so Odoo stores it
# verbatim and the customer reads raw tags in their mail. It has reached real
# customers more than once, and the reply that follows is always an apology.
# Repair it here instead of sending it.
_ESCAPED_TAG_RE = re.compile(r"&lt;\s*/?\s*[a-zA-Z][a-zA-Z0-9]*(?:\s[^&]*?)?\s*/?&gt;")
_REAL_TAG_RE = re.compile(r"<\s*/?\s*[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*?)?\s*/?>")


def _repair_escaped_body(body: str) -> Tuple[str, bool]:
    """Unescape a body whose markup is entirely escaped. Returns (body, repaired).

    Fires only when the body carries escaped tags and no real ones, so a
    message that deliberately shows markup inside real HTML (a <pre> block
    quoting &lt;p&gt;) is left alone.

    The case deliberately dropped: a tag-free plain-text body that quotes
    "&lt;p&gt;" on purpose becomes markup. Nobody writes that into a chatter
    message, and the alternative -- mailing a customer raw tags -- is worse.
    """
    if not body or _REAL_TAG_RE.search(body) or not _ESCAPED_TAG_RE.search(body):
        return body, False
    repaired = html.unescape(body)
    if not _REAL_TAG_RE.search(repaired):
        return body, False
    return repaired, True
