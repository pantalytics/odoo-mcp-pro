# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""A size in words for a refusal: "25 MB", not "26214400 bytes"."""

from __future__ import annotations

_UNITS = ((1024**3, "GB"), (1024**2, "MB"), (1024, "KB"))


def size_words(size: int) -> str:
    """``size`` bytes the way a person says it, in binary units (1 MB = 1024 KB)."""
    for unit, word in _UNITS:
        if size >= unit:
            return f"{round(size / unit, 1):g} {word}"
    return f"{size} bytes"
