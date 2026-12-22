"""The upload pages' brand: Murecho (OFL, see OFL.txt), the logo and one
stylesheet, shared by ``upload_page.html`` and ``upload_batch_page.html``.

Both go into the page itself as ``data:`` URLs, so neither upload route
gains a path and the page asks nothing of another host."""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

_HERE = Path(__file__).parent


def _data_url(name: str, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode((_HERE / name).read_bytes()).decode("ascii")


@lru_cache(maxsize=1)
def brand() -> dict:
    """The page placeholders the brand fills: ``{{BRAND_CSS}}`` and ``{{LOGO}}``."""
    css = (_HERE / "brand.css").read_text(encoding="utf-8")
    css = css.replace("{{FONT}}", _data_url("murecho-latin.woff2", "font/woff2"))
    return {"{{BRAND_CSS}}": css, "{{LOGO}}": _data_url("logo.png", "image/png")}


def apply(body: str) -> str:
    """``body`` with the brand's placeholders filled in."""
    for name, value in brand().items():
        body = body.replace(name, value)
    return body
