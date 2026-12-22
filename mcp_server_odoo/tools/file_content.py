# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""What a file's bytes say it is, checked before it goes into Odoo.

A live test (2026-12-22) put a Windows program named ``.pdf`` into Odoo as
``application/pdf``: Odoo keeps the mimetype it is given. So every road a
file takes into Odoo (``file_upload`` direct, by page or from a batch, and
``binary_field_set``) asks ``checked_mime_type`` first. It refuses a program
outright, refuses anything but an image for an Image field, and when the
bytes are a known type the declared one disagrees with, the bytes win.
"""

from __future__ import annotations

from typing import Optional

from ..error_handling import ValidationError
from .files import sniff_mime_type

_EXECUTABLES = (
    b"\x7fELF",  # Linux and most Unix
    b"\xfe\xed\xfa\xce",  # Mach-O, 32-bit
    b"\xfe\xed\xfa\xcf",  # Mach-O, 64-bit
    b"\xce\xfa\xed\xfe",  # Mach-O, 32-bit, little-endian
    b"\xcf\xfa\xed\xfe",  # Mach-O, 64-bit, little-endian
    b"\xca\xfe\xba\xbe",  # Mach-O universal (and Java classes)
    b"#!",  # a script with an interpreter line
)

_IMAGES = (
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/svg+xml",
    "image/x-icon",
    "image/bmp",
    "image/tiff",
)

_NOT_ZIP = ("application/pdf", "text/", "image/", "audio/", "video/")
"""Declared types that cannot be a zip inside. Any other declared type stays
when the bytes are a zip: .docx, .xlsm, .vsdx, .kmz, .apk, iWork are all zips."""


def _is_windows_program(data: bytes) -> bool:
    """A DOS/PE header: "MZ", and at 0x3C the offset of "PE\\0\\0" in the file.
    "MZ" alone starts ordinary text too ("MZ-1001,...")."""
    if len(data) < 64 or not data.startswith(b"MZ"):
        return False
    pe = int.from_bytes(data[0x3C:0x40], "little")
    return 64 <= pe <= len(data) - 4 and data[pe : pe + 4] == b"PE\x00\x00"


_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}


def _refuse(reason: str, sentence: str) -> ValidationError:
    """A refusal with a fixed word first, for a caller to branch on."""
    return ValidationError(f"{reason}: {sentence}", code=reason)


def checked_mime_type(data: bytes, declared: Optional[str], *, image_field: bool = False) -> str:
    """The type to store for ``data``, or a refusal (``executable_refused``,
    ``not_an_image``). ``declared`` is what the client, the page or the file
    name said; it is kept unless the bytes are a known type that disagrees."""
    if data.startswith(_EXECUTABLES) or _is_windows_program(data):
        raise _refuse(
            "executable_refused",
            "This file is a program. Programs do not go into Odoo, so nothing was written.",
        )
    sniffed = sniff_mime_type(data)
    if image_field and sniffed not in _IMAGES:
        raise _refuse(
            "not_an_image",
            "This field takes an image (PNG, JPEG, GIF, WebP, SVG, BMP, ICO or TIFF), "
            "and this file is not one. Nothing was written.",
        )
    declared = (declared or "").strip().lower()
    declared = _ALIASES.get(declared, declared)
    if sniffed == "application/octet-stream":
        return declared or sniffed
    generic = ("", "application/octet-stream")
    if sniffed == "application/zip" and declared not in generic:
        if not declared.startswith(_NOT_ZIP):
            return declared
    return sniffed
