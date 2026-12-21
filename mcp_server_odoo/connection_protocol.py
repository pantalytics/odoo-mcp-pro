"""Connection protocol for Odoo MCP Server.

Defines the interface that all Odoo connection implementations must satisfy.
Both OdooConnection (XML-RPC) and OdooJSON2Connection (JSON/2) conform to
this protocol, allowing tools and resources to be transport-agnostic.
"""

from typing import Any, Dict, List, Optional, Protocol, Union, runtime_checkable


@runtime_checkable
class OdooConnectionProtocol(Protocol):
    """Protocol defining the Odoo connection interface.

    Any class implementing this protocol can be used as the connection
    backend for MCP tools and resources.
    """

    @property
    def is_connected(self) -> bool: ...

    @property
    def is_authenticated(self) -> bool: ...

    @property
    def uid(self) -> Optional[int]: ...

    @property
    def database(self) -> Optional[str]: ...

    def connect(self) -> None: ...

    def disconnect(self) -> None: ...

    def authenticate(self, database: Optional[str] = None) -> None: ...

    def search(
        self, model: str, domain: List[Union[str, List[Any]]], **kwargs: Any
    ) -> List[int]: ...

    def read(
        self, model: str, ids: List[int], fields: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]: ...

    def search_read(
        self,
        model: str,
        domain: List[Union[str, List[Any]]],
        fields: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> List[Dict[str, Any]]: ...

    def search_count(self, model: str, domain: List[Union[str, List[Any]]]) -> int: ...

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
        """Group records and aggregate them in Odoo.

        Args:
            groupby: Groupby specs, e.g. ['product_id', 'date:month'].
            aggregates: `field:func` specs only, e.g. ['price_subtotal:sum'];
                `__count` is always returned and must not be passed.
            order: Order on groupby or aggregate specs, e.g.
                'price_subtotal:sum desc'.

        Returns one dict per group, keyed by each groupby spec, each
        aggregate spec and `__count`, without Odoo's per-group domain.
        Many2one values are [id, name]; date groups are [range start, label]
        (label only on Odoo 14).
        """
        ...

    def fields_get(
        self, model: str, attributes: Optional[List[str]] = None
    ) -> Dict[str, Dict[str, Any]]: ...

    def create(
        self, model: str, values: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> int: ...

    def create_bulk(
        self,
        model: str,
        vals_list: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> List[int]: ...

    def load_records(
        self,
        model: str,
        fields: List[str],
        data: List[List[str]],
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]: ...

    def write(
        self,
        model: str,
        ids: List[int],
        values: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> bool: ...

    def unlink(self, model: str, ids: List[int]) -> bool: ...

    def check_access_rights(self, model: str, operation: str) -> bool: ...

    def get_server_version(self) -> Optional[Dict[str, Any]]: ...

    def call_method(
        self,
        model: str,
        method: str,
        /,
        ids: Optional[List[int]] = None,
        **kwargs: Any,
    ) -> Any:
        """Call an arbitrary ORM method on a model or recordset.

        Transport-agnostic wrapper around `execute_kw` (XML-RPC) /
        `_call` (JSON/2). Use for non-CRUD methods like `message_post`,
        `action_confirm`, `activity_schedule`, etc.

        Args:
            model: Odoo model name.
            ids: Recordset ids — pass for record-level methods. Omit
                for class-level (`@api.model`) methods.
            **kwargs: Keyword arguments forwarded to the Odoo method.
                `model` and `method` are positional-only, so a method with an
                argument of its own called `model` (e.g.
                `ir.actions.report.get_valid_action_reports`) still gets it.

        Returns:
            Whatever the Odoo method returns.
        """
        ...
