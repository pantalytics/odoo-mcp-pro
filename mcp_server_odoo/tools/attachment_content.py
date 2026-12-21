# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""``datas`` on an Odoo that only has ``raw`` (#238).

Odoo saas-19.3, 20 and later dropped ``ir.attachment.datas`` and keep ``raw``,
which takes the same base64 string over RPC (files.attachment_content_field).
Agents still create attachments with ``datas``, as every Odoo before did, and
were refused with "Unknown field 'datas'" hundreds of times. On such an Odoo
the create and update tools write ``datas`` as ``raw``: same bytes, the
field this Odoo has. Every other model and every Odoo with ``datas`` is left
as it is.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ._common import logger
from .files import attachment_content_field

_MODEL = "ir.attachment"


async def map_attachment_content(
    connection: Any, model: str, vals_list: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """`vals_list` with ``datas`` written as ``raw`` where this Odoo has only ``raw``.

    New dicts, the caller's are not changed. A dict that names both is left
    alone, so Odoo's own refusal stands rather than a guess at which one counts.
    """
    if model != _MODEL or not any(
        isinstance(v, dict) and "datas" in v and "raw" not in v for v in vals_list
    ):
        return vals_list
    try:
        content = await attachment_content_field(connection)
    except Exception as e:  # neither field, or fields_get failed: Odoo says why
        logger.debug("ir.attachment content field unknown: %s", e)
        return vals_list
    if content != "raw":
        return vals_list
    mapped = []
    for vals in vals_list:
        if isinstance(vals, dict) and "datas" in vals and "raw" not in vals:
            vals = {("raw" if k == "datas" else k): v for k, v in vals.items()}
        mapped.append(vals)
    return mapped
