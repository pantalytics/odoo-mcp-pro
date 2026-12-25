"""The text of a file in Odoo, for ``file_get(as_text=True)``.

A vendor bill that came in by mail is a PDF on a record. Handing the user a
link does not let the assistant enter it, and its base64 costs more tokens than
the assistant has. Three sources, in this order:

1. what Odoo indexed itself (``index_content``; its app "Attachments List and
   Document Indexation" reads PDF and Office files);
2. the bytes, when the file is text;
3. the PDF, when the optional reader is installed (``pip install
   odoo-mcp-pro[pdf]``), in a process of its own.

A scan has no text, and that is what the answer then says.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from ..error_handling import ValidationError
from ._common import logger

MAX_TEXT = 40_000
PDF_TIMEOUT = 30

_READERS = threading.Semaphore(2)
"""Each reader may use 768 MB, so two at a time for the whole server."""

_CHILD = Path(__file__).with_name("pdf_text_child.py")

_TEXT_TYPES = ("application/xml", "application/json", "message/rfc822")

_NOT_INDEXED = ("", "application", "image", "audio", "video")
"""What Odoo puts in ``index_content`` when it did not read the file."""

_REASONS = {
    "no_reader": (
        "this server has no PDF reader and Odoo did not index it. Install the server with the "
        "'pdf' extra, or Odoo's app attachment_indexation"
    ),
    "password": "the PDF asks for a password",
    "unreadable": "the PDF cannot be read",
    "timeout": "reading the PDF took too long",
}


def indexed_text(connection: Any, attachment_id: Optional[int]) -> str:
    """Odoo's own text of the attachment, or "" when it has none."""
    if attachment_id is None:
        return ""
    try:
        rows = connection.read("ir.attachment", [attachment_id], ["index_content"])
        text = rows[0].get("index_content") if rows else ""
    except Exception as e:
        logger.debug("no index_content for attachment %s: %s", attachment_id, e)
        return ""
    text = text.strip() if isinstance(text, str) else ""
    return "" if text in _NOT_INDEXED else text


def text_of(data: bytes, mime_type: str) -> str:
    """The text in the file itself. Raises when the type holds none, or when it
    cannot be read; "" is a PDF without text."""
    if mime_type.startswith("text/") or mime_type in _TEXT_TYPES:
        return _decoded(data)
    if data.startswith(b"%PDF-") or mime_type == "application/pdf":
        return _pdf_text(data)
    raise ValidationError(f"No text: a file of type {mime_type} cannot be read as text")


def _decoded(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _pdf_text(data: bytes) -> str:
    try:
        with _READERS:
            done = subprocess.run(
                [sys.executable, "-I", str(_CHILD), str(MAX_TEXT)],
                input=data,
                capture_output=True,
                timeout=PDF_TIMEOUT,
                env={},
                check=False,
            )
        answer = json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        answer = {"error": "timeout"}
    except (OSError, ValueError):
        answer = {"error": "unreadable"}
    if "error" in answer:
        raise ValidationError(f"No text: {_REASONS[answer['error']]}")
    return str(answer.get("text") or "").strip()
