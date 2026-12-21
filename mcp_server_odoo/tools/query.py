# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025 Andrey Ivanov <ivnv.xd@gmail.com>
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
#
# Derived from mcp-server-odoo (https://github.com/ivnvxd/mcp-server-odoo).
# This file stays under the Mozilla Public License 2.0; see LICENSE.MPL-2.0.
"""Search and get-record MCP tools."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple, Union

from mcp.types import ToolAnnotations

from ..access_control import AccessControlError
from ..error_handling import NotFoundError, ValidationError
from ..error_sanitizer import ErrorSanitizer
from ..logging_config import perf_logger
from ..odoo_connection import OdooConnectionError
from ..schemas import FieldSelectionMetadata, RecordResult, SearchResult
from ._common import (
    DomainArg,
    FieldsArg,
    _current_sub,
    logger,
    odoo_error_as_validation,
    parse_domain,
    parse_fields,
    run_blocking,
    validate_access,
)
from .field_hints import domain_field_names, drop_unknown_fields, unknown_fields_hint
from .formatting import FILES_LEFT_OUT_NOTE

# What one record_search answer may hold, in characters of JSON. The record
# count alone was no cap: 500 records of ir.model.fields with every field came
# to 736 KB, more than a client keeps in context, so the answer was dropped
# with no way to continue. Counted on compact JSON; the answer the client
# gets is indented, about a third larger, so this lands near 80 KB there.
SEARCH_ANSWER_BUDGET = 60_000


def cut_to_budget(
    records: List[Dict[str, Any]], budget: int = SEARCH_ANSWER_BUDGET
) -> Tuple[List[Dict[str, Any]], bool]:
    """The records that fit in `budget`, and whether any were cut. Never empty
    when records were found: one record over the budget is still returned."""
    used = 0
    for index, record in enumerate(records):
        used += len(json.dumps(record, default=str))
        if used > budget and index > 0:
            return records[:index], True
    return records, False


class QueryToolsMixin:
    """record_search and record_get tools."""

    def _register_query_tools(self):
        """Register query tool handlers with the MCP server."""

        @self.tool(
            title="Search Records",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )
        async def record_search(
            model: str,
            domain: DomainArg = None,
            fields: FieldsArg = None,
            limit: int = 100,
            offset: int = 0,
            order: Optional[str] = None,
            connection: Optional[str] = None,
        ) -> SearchResult:
            """Search for records in an Odoo model.

            Args:
                model: The Odoo model name (e.g., 'res.partner')
                domain: Odoo domain filter as JSON text, e.g.
                    '[["is_company", "=", true]]'. Omit for all records.
                fields: Field names, e.g. ["field1", "field2"]. Omit for a smart
                    selection of common fields. ["__all__"] returns ALL fields
                    (warning: may cause serialization errors). A name the model
                    does not have is left out and named in `warnings`.
                limit: Maximum number of records to return
                offset: Number of records to skip
                order: Sort order (e.g., 'name asc')
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Search results with records, total count, and pagination info.
                A large answer is cut short: `has_more` and `next_offset` say
                where to continue.
            """
            result = await self._handle_search_tool(
                model, domain, fields, limit, offset, order, connection
            )
            self._track_usage(_current_sub.get(), "record_search")
            return SearchResult(**result)

        @self.tool(
            title="Get Record",
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=False,
            ),
        )
        async def record_get(
            model: str,
            record_id: int,
            fields: FieldsArg = None,
            connection: Optional[str] = None,
        ) -> RecordResult:
            """Get a specific record by ID with smart field selection.

            This tool supports selective field retrieval to optimize performance and response size.
            By default, returns a smart selection of commonly-used fields based on the model's field metadata.

            Args:
                model: The Odoo model name (e.g., 'res.partner')
                record_id: The record ID
                fields: Field selection options:
                    - None (default): Returns smart selection of common fields
                    - ["field1", "field2", ...]: Returns only specified fields
                    - ["__all__"]: Returns ALL fields (warning: can be very large)
                    A name the model does not have is left out and named in `warnings`.

            Workflow for field discovery:
            1. To see all available fields for a model, use the resource:
               read("odoo://res.partner/fields")
            2. Then request specific fields:
               record_get("res.partner", 1, fields=["name", "email", "phone"])

            Examples:
                # Get smart defaults (recommended)
                record_get("res.partner", 1)

                # Get specific fields only
                record_get("res.partner", 1, fields=["name", "email", "phone"])

                # Get ALL fields (use with caution)
                record_get("res.partner", 1, fields=["__all__"])

            Args:
                connection: Optional. Target a specific Odoo connection by the id
                    from server_info_get's `connections` list. Hosted multi-tenant
                    only; ignored when self-hosting a single connection.

            Returns:
                Record data with requested fields. When using smart defaults,
                includes metadata with field statistics.
            """
            result = await self._handle_get_record_tool(model, record_id, fields, connection)
            self._track_usage(_current_sub.get(), "record_get")
            return result

    async def _handle_search_tool(
        self,
        model: str,
        domain: Optional[Any],
        fields: Optional[Any],
        limit: int,
        offset: int,
        order: Optional[str],
        connection_selector: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Handle search tool request."""
        connection = None
        parsed_domain: Any = None
        parsed_fields: Any = None
        try:
            connection, access_controller, sub = await self._get_user_context(connection_selector)
            with perf_logger.track_operation("tool_search", model=model):
                # Check model access
                await validate_access(connection, access_controller, model, "read")

                # Ensure we're connected
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                parsed_domain = parse_domain(domain)
                # A list, a JSON array string or "name, email".
                parsed_fields = parse_fields(fields)
                # A field the model lacks is left out and named (#204).
                warnings: List[str] = []
                if isinstance(parsed_fields, list) and parsed_fields != ["__all__"]:
                    parsed_fields, warnings = await drop_unknown_fields(
                        connection, model, parsed_fields
                    )

                # Set defaults. Over the cap means "as many as you allow", so
                # give the cap; the result's `limit` says what was used.
                if limit <= 0:
                    limit = self.config.default_limit
                elif limit > self.config.max_limit:
                    limit = self.config.max_limit

                # Get total count
                total_count = await run_blocking(
                    connection, connection.search_count, model, parsed_domain
                )

                # Search for records
                record_ids = await run_blocking(
                    connection,
                    connection.search,
                    model,
                    parsed_domain,
                    limit=limit,
                    offset=offset,
                    order=order,
                )

                # Determine which fields to fetch
                fields_to_fetch = parsed_fields
                files_left_out: List[str] = []
                if parsed_fields is None:
                    # Use smart field selection to avoid serialization issues.
                    # This may call connection.fields_get (network on a cold
                    # cache), so run it off-loop under the connection lock.
                    fields_to_fetch = await run_blocking(
                        connection, self._get_smart_default_fields, model, connection
                    )
                    logger.debug(
                        f"Using smart defaults for {model} search: {len(fields_to_fetch) if fields_to_fetch else 'all'} fields"
                    )
                elif parsed_fields == ["__all__"]:
                    # Every field but images and files (base64 each).
                    fields_to_fetch, files_left_out = await run_blocking(
                        connection, self._all_fields_but_files, model, connection
                    )

                # Read records
                records = []
                if record_ids:
                    records = await run_blocking(
                        connection, connection.read, model, record_ids, fields_to_fetch
                    )
                    # Process datetime fields in each record (may call
                    # fields_get; keep it off the loop too).
                    records = await run_blocking(
                        connection,
                        lambda recs: [
                            self._process_record_dates(record, model, connection) for record in recs
                        ],
                        records,
                    )

                records, cut = cut_to_budget(records)
                next_offset = offset + len(records)
                result: Dict[str, Any] = {
                    "records": records,
                    "total": total_count,
                    "limit": limit,
                    "offset": offset,
                    "model": model,
                    "has_more": next_offset < total_count,
                }
                if result["has_more"]:
                    result["next_offset"] = next_offset
                if warnings:
                    result["warnings"] = warnings
                notes = []
                if cut:
                    notes.append(
                        f"Cut at {len(records)} of {total_count} records to keep the "
                        "answer readable. Ask for fewer fields, or call again with "
                        f"offset={next_offset}."
                    )
                if files_left_out:
                    notes.append(FILES_LEFT_OUT_NOTE.format(names=", ".join(files_left_out)))
                if notes:
                    result["message"] = " ".join(notes)
                return result

        except ValidationError:
            raise
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            names = domain_field_names(parsed_domain)
            if isinstance(parsed_fields, list) and parsed_fields != ["__all__"]:
                names += [n for n in parsed_fields if isinstance(n, str)]
            hint = await unknown_fields_hint(connection, model, e, names)
            raise (hint or odoo_error_as_validation(e)) from e
        except Exception as e:
            logger.error(f"Error in record_search tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Search failed: {sanitized_msg}") from e

    async def _handle_get_record_tool(
        self,
        model: str,
        record_id: int,
        fields: Optional[Union[List[str], str]],
        connection_selector: Optional[str] = None,
    ) -> RecordResult:
        """Handle get record tool request."""
        connection = None
        fields = parse_fields(fields)
        try:
            connection, access_controller, sub = await self._get_user_context(connection_selector)
            with perf_logger.track_operation("tool_get_record", model=model):
                # Check model access
                await validate_access(connection, access_controller, model, "read")

                # Ensure we're connected
                if not connection.is_authenticated:
                    raise ValidationError("Not authenticated with Odoo")

                # Determine which fields to fetch
                fields_to_fetch = fields
                files_left_out: List[str] = []
                warnings: List[str] = []
                use_smart_defaults = False
                total_fields = None
                field_selection_method = "explicit"

                if fields is None:
                    # Use smart field selection (may hit fields_get -> off-loop)
                    fields_to_fetch = await run_blocking(
                        connection, self._get_smart_default_fields, model, connection
                    )
                    use_smart_defaults = True
                    field_selection_method = "smart_defaults"
                    logger.debug(
                        f"Using smart defaults for {model}: {len(fields_to_fetch) if fields_to_fetch else 'all'} fields"
                    )
                elif fields == ["__all__"]:
                    # Every field but images and files (base64 each).
                    fields_to_fetch, files_left_out = await run_blocking(
                        connection, self._all_fields_but_files, model, connection
                    )
                    field_selection_method = "all"
                else:
                    # Specific fields requested; one the model lacks is left out (#204)
                    fields_to_fetch, warnings = await drop_unknown_fields(connection, model, fields)
                    fields = fields_to_fetch

                # Read the record
                records = await run_blocking(
                    connection, connection.read, model, [record_id], fields_to_fetch
                )

                if not records:
                    raise ValidationError(f"Record not found: {model} with ID {record_id}")

                # Process datetime fields in the record (may call fields_get)
                record = await run_blocking(
                    connection, self._process_record_dates, records[0], model, connection
                )

                # Build metadata when using smart defaults
                metadata = None
                if use_smart_defaults:
                    try:
                        all_fields_info = await run_blocking(
                            connection, connection.fields_get, model
                        )
                        total_fields = len(all_fields_info)
                    except Exception:
                        pass

                    metadata = FieldSelectionMetadata(
                        fields_returned=len(record),
                        field_selection_method=field_selection_method,
                        total_fields_available=total_fields,
                        note=f"Limited fields returned for performance. Use fields=['__all__'] for all fields or see odoo://{model}/fields for available fields.",
                    )

                if files_left_out:
                    metadata = FieldSelectionMetadata(
                        fields_returned=len(record),
                        field_selection_method=field_selection_method,
                        note=FILES_LEFT_OUT_NOTE.format(names=", ".join(files_left_out)),
                    )

                return RecordResult(record=record, metadata=metadata, warnings=warnings or None)

        except ValidationError:
            raise
        except NotFoundError as e:
            raise ValidationError(str(e)) from e
        except AccessControlError as e:
            raise ValidationError(f"AccessError: {e}") from e
        except OdooConnectionError as e:
            names = [n for n in fields or [] if isinstance(n, str) and n != "__all__"]
            hint = await unknown_fields_hint(connection, model, e, names)
            raise (hint or odoo_error_as_validation(e)) from e
        except Exception as e:
            logger.error(f"Error in record_get tool: {e}")
            sanitized_msg = ErrorSanitizer.sanitize_message(str(e))
            raise ValidationError(f"Failed to get record: {sanitized_msg}") from e
