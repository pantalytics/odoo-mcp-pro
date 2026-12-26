"""ORM methods for the Odoo JSON/2 connection.

This module provides Json2OrmMixin, a plain mixin class implementing the
ORM wrappers (search, read, create, write, unlink, ...) that delegate to
`self._call` on OdooJSON2Connection. All instance attributes it references
are initialized in `OdooJSON2Connection.__init__`.

Transport code (HTTP client, _call, error parsing) lives in
`odoo_json2_connection.py` — keep it there.
"""

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Union

from .exceptions import BLOCKED, OdooConnectionError, OdooExecutionError, OdooTimeoutError
from .performance import select_field_attributes

logger = logging.getLogger(__name__)


_MISSING_ARGUMENT = re.compile(r"[Mm]issing a required argument: '(\w+)'")


def _call_with_values(
    call: Callable[..., Any], model: str, method: str, name: str, values: Any, **rest: Any
) -> Any:
    """``create`` or ``write``, with the values under the name the model uses.

    JSON/2 passes arguments by name, and a module may call its own
    differently (``def write(self, values)``). Odoo then answers "Missing a
    required argument: 'values'". It checks the names before it calls the
    method, so nothing ran and sending it once more is not a second write.
    """
    try:
        return call(model, method, **{name: values}, **rest)
    except OdooExecutionError as e:
        asked = _MISSING_ARGUMENT.search(str(e))
        if e.status_code != 422 or asked is None or asked[1] in (name, *rest):
            raise
        logger.info(f"{model}.{method} names its values '{asked[1]}'")
        return call(model, method, **{asked[1]: values}, **rest)


class Json2OrmMixin:
    """Mixin with ORM methods delegating through the JSON/2 transport."""

    def search(self, model: str, domain: List[Union[str, List[Any]]], **kwargs: Any) -> List[int]:
        """Search for record IDs matching a domain.

        Args:
            model: Odoo model name
            domain: Domain filter
            **kwargs: limit, offset, order

        Returns:
            List of matching record IDs
        """
        return self._call(model, "search", domain=domain, **kwargs)

    def read(
        self, model: str, ids: List[int], fields: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """Read records by IDs.

        Args:
            model: Odoo model name
            ids: Record IDs to read
            fields: Field names to return (None = all fields)

        Returns:
            List of record dicts
        """
        kwargs: Dict[str, Any] = {"ids": ids}
        if fields:
            kwargs["fields"] = fields
        return self._call(model, "read", **kwargs)

    def search_read(
        self,
        model: str,
        domain: List[Union[str, List[Any]]],
        fields: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> List[Dict[str, Any]]:
        """Search and read in one call.

        Args:
            model: Odoo model name
            domain: Domain filter
            fields: Field names to return
            **kwargs: limit, offset, order

        Returns:
            List of record dicts
        """
        if fields:
            kwargs["fields"] = fields
        return self._call(model, "search_read", domain=domain, **kwargs)

    def search_count(self, model: str, domain: List[Union[str, List[Any]]]) -> int:
        """Count records matching a domain.

        Args:
            model: Odoo model name
            domain: Domain filter

        Returns:
            Number of matching records
        """
        return self._call(model, "search_count", domain=domain)

    def read_group(
        self,
        model: str,
        domain: List[Union[str, List[Any]]],
        groupby: List[str],
        aggregates: List[str],
        order: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Grouped aggregates via `formatted_read_group` (Odoo 19+).

        `read_group` is deprecated in 19 and takes other arguments in 20;
        `formatted_read_group` (web module) is stable across both. See
        `OdooConnectionProtocol.read_group` for the row shape.
        """
        kwargs: Dict[str, Any] = {
            "domain": domain,
            "groupby": groupby,
            "aggregates": [*aggregates, "__count"],
            "offset": offset,
        }
        if order:
            kwargs["order"] = order
        if limit is not None:
            kwargs["limit"] = limit
        groups = self._call(model, "formatted_read_group", **kwargs)
        return [
            {key: value for key, value in group.items() if key not in ("__extra_domain", "__fold")}
            for group in groups
        ]

    def fields_get(
        self, model: str, attributes: Optional[List[str]] = None
    ) -> Dict[str, Dict[str, Any]]:
        """Get field definitions for a model.

        The full answer is cached per model; `attributes` are cut from it, so a
        call that names some attributes does not go back to Odoo either.

        Args:
            model: Odoo model name
            attributes: Field attributes to include in response

        Returns:
            Dict mapping field names to their metadata
        """
        if model in self._fields_cache:
            logger.debug(f"Field definitions for {model} retrieved from cache")
        else:
            self._fields_cache[model] = self._call(model, "fields_get")
        return select_field_attributes(self._fields_cache[model], attributes)

    def forget_fields(self, model: str) -> None:
        """Drop the cached fields_get answer for `model`; the next call asks Odoo."""
        self._fields_cache.pop(model, None)

    def create(
        self, model: str, values: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> int:
        """Create a new record.

        Args:
            model: Odoo model name
            values: Field values for the new record
            context: Optional Odoo context. Needed for records whose defaults
                depend on it, e.g. transient wizards that read active_model /
                active_ids / default_* from the context.

        Returns:
            ID of the created record
        """
        # Odoo 19 JSON/2 expects vals_list (list of dicts) for create
        result = _call_with_values(
            self._call, model, "create", "vals_list", [values], context=context
        )
        # Invalidate field cache for this model (in case of computed fields)
        self._fields_cache.pop(model, None)
        # create returns a list of IDs; extract the single ID
        record_id = result[0] if isinstance(result, list) else result
        logger.info(f"Created {model} record with ID {record_id}")
        return record_id

    def create_bulk(
        self,
        model: str,
        vals_list: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> List[int]:
        """Create multiple records in a single call.

        Args:
            model: Odoo model name
            vals_list: List of dicts, each containing field values for one record
            context: Optional Odoo context, e.g. the company to create in

        Returns:
            List of IDs of the created records
        """
        result = _call_with_values(
            self._call, model, "create", "vals_list", vals_list, context=context
        )
        self._fields_cache.pop(model, None)
        if not isinstance(result, list):
            result = [result]
        logger.info(f"Bulk created {len(result)} {model} record(s)")
        return result

    def load_records(
        self,
        model: str,
        fields: List[str],
        data: List[List[str]],
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Import records using Odoo's load() method with external ID support.

        Args:
            model: Odoo model name (e.g., 'res.partner')
            fields: List of field names. Use 'id' for external ID column.
            data: List of rows, each row is a list of string values.
            context: Optional context dict (e.g., {'tracking_disable': True})

        Returns:
            Dict with 'ids' (created/updated record IDs) and 'messages' (errors)
        """
        kwargs: Dict[str, Any] = {"fields": fields, "data": data}
        if context:
            kwargs["context"] = context
        result = self._call(model, "load", **kwargs)
        self._fields_cache.pop(model, None)
        logger.info(
            f"Loaded {len(data)} row(s) into {model}: "
            f"{len(result.get('ids') or [])} OK, "
            f"{len(result.get('messages', []))} messages"
        )
        return result

    def write(
        self,
        model: str,
        ids: List[int],
        values: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Update existing records.

        Args:
            model: Odoo model name
            ids: Record IDs to update
            values: Field values to update
            context: Optional Odoo context, e.g. the company to write in

        Returns:
            True if successful
        """
        result = _call_with_values(
            self._call, model, "write", "vals", values, ids=ids, context=context
        )
        logger.info(f"Updated {len(ids)} {model} record(s)")
        return result

    def unlink(self, model: str, ids: List[int]) -> bool:
        """Delete records.

        Args:
            model: Odoo model name
            ids: Record IDs to delete

        Returns:
            True if successful
        """
        result = self._call(model, "unlink", ids=ids)
        logger.info(f"Deleted {len(ids)} {model} record(s)")
        return result

    def check_access_rights(self, model: str, operation: str) -> bool:
        """Check if the current user has the given access right on a model.

        Calls Odoo's public ``has_access`` on the empty recordset (model-level
        check), which works for all users regardless of admin status. JSON/2
        only runs on Odoo 19+, where ``has_access`` exists; Odoo 20 removed the
        older ``check_access_rights``.

        Args:
            model: Odoo model name (e.g., 'res.partner')
            operation: One of 'read', 'write', 'create', 'unlink'

        Returns:
            True if access is granted, False if Odoo denied it

        Raises:
            OdooConnectionError: any failure that is not Odoo's answer about rights
        """
        try:
            result = self._call(model, "has_access", operation=operation)
            return bool(result)
        except OdooTimeoutError:
            # The server is not answering; the other CRUD probes would each
            # eat the same full timeout. Propagate so the caller stops probing.
            raise
        except OdooConnectionError as e:
            # If has_access returns 404, the method may not be exposed
            # via JSON/2 on this Odoo instance. Assume access is granted and let
            # the actual operation fail with a clear error if not permitted.
            if getattr(e, "status_code", None) == 404:
                logger.debug(f"has_access not available for {model}, assuming allowed")
                return True
            # A transport failure (502 from a proxy, dropped socket) says
            # nothing about rights. Returning False here was cached for five
            # minutes as "Access denied" on every call to the model.
            if not isinstance(e, OdooExecutionError):
                raise
            # A firewall's 403 says nothing about rights either, and the model
            # needs its message, not "Operation not allowed".
            if e.error_type == BLOCKED:
                raise
            # A 401 is the key, not the rights: expired or revoked. Read as
            # False it was cached for five minutes as "not allowed" and sent
            # the person to their admin for rights they still have.
            if e.status_code == 401:
                raise
            # Only Odoo's own refusal is an answer about rights. Anything else
            # with an envelope (a 500 while a module upgrade runs, a 422) was
            # cached for five minutes as "not allowed"; let Odoo's own message
            # reach the caller instead, and cache nothing.
            if e.error_type == "AccessError" or e.status_code == 403:
                return False
            raise

    def call_method(
        self,
        model: str,
        method: str,
        /,
        ids: Optional[List[int]] = None,
        **kwargs: Any,
    ) -> Any:
        """Transport-agnostic recordset method call (JSON/2 backend).

        See `OdooConnectionProtocol.call_method` for semantics. JSON/2
        passes the recordset as `ids` in the request body.
        """
        body: Dict[str, Any] = {}
        if ids is not None:
            body["ids"] = list(ids)
        body.update(kwargs)
        return self._call(model, method, **body)

    def get_server_version(self) -> Optional[Dict[str, Any]]:
        """Get Odoo server version information.

        Returns:
            Version info dict, or None if not connected
        """
        if not self._connected:
            return None
        return self._version
