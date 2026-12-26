"""Odoo JSON/2 API connection management.

This module provides the OdooJSON2Connection class for connecting to
Odoo 19+ via the JSON/2 external API endpoint (/json/2/).

The JSON/2 API is Odoo 19's replacement for XML-RPC and JSON-RPC, which
are deprecated since 19 and still present in 20. From Odoo 20 on, /json/2
only accepts API keys with scope 'rpc' (the default when creating a key).

Reference: https://www.odoo.com/documentation/19.0/developer/reference/external_api.html
"""

import logging
import re
import threading
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from curl_cffi import requests as cffi_requests
from curl_cffi.requests.errors import RequestsError

from .config import OdooConfig
from .dial_guard import DialRefused, curl_options
from .error_sanitizer import ErrorSanitizer
from .exceptions import (  # noqa: F401
    BLOCKED,
    OdooConnectionError,
    OdooExecutionError,
    OdooTimeoutError,
    odoo_unreachable,
)
from .odoo_json2_orm import Json2OrmMixin

logger = logging.getLogger(__name__)

# What Odoo itself accepts as a model and a method name. Both become part of
# the URL path, where "../", "?", "#" or "%2e" would name another endpoint
# than the one that was checked.
_MODEL_NAME = re.compile(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*")
_METHOD_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _require_plain_name(kind: str, value: Any, pattern: "re.Pattern[str]") -> None:
    """Refuse a model or method name that is more than a name."""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise OdooExecutionError(
            f"ValueError: {value!r} is not a valid Odoo {kind} name",
            error_type="ValueError",
        )


def _reject_non_ascii(label: str, value: Optional[str], hint: str) -> None:
    """Refuse a header value that cannot be sent over HTTP, with a clear reason."""
    if not value or value.isascii():
        return
    bad = next(c for c in value if not c.isascii())
    raise OdooConnectionError(
        f"Authentication failed: the {label} contains a character ({bad!r}) "
        f"that cannot be sent in an HTTP header. {hint}"
    )


class OdooJSON2Connection(Json2OrmMixin):
    """Manages connections to Odoo via the JSON/2 API.

    The JSON/2 API uses simple HTTP POST requests with Bearer token auth.
    Each request is a POST to /json/2/{model}/{method} with a flat JSON body.

    Key differences from XML-RPC:
    - Auth via Authorization: Bearer header (not uid+password per call)
    - Database via X-Odoo-Database header
    - All arguments are named (no positional args)
    - ids and context are top-level keys in request body
    - Responses are raw JSON (no RPC envelope)
    - Proper HTTP status codes for errors
    """

    DEFAULT_TIMEOUT = 30

    def __init__(self, config: OdooConfig, timeout: int = DEFAULT_TIMEOUT):
        """Initialize connection with configuration.

        Args:
            config: OdooConfig object with connection parameters
            timeout: HTTP request timeout in seconds
        """
        self.config = config
        self.timeout = timeout

        # Parse and validate URL
        parsed = urlparse(config.url)
        if parsed.scheme not in ("http", "https"):
            raise OdooConnectionError(f"Invalid URL scheme: {parsed.scheme}. Must be http or https")
        if not parsed.hostname:
            raise OdooConnectionError("Invalid URL: missing hostname")

        self._base_url = config.url.rstrip("/")
        self._json2_url = f"{self._base_url}/json/2"

        # Connection state
        self._connected = False
        self._authenticated = False
        self._uid: Optional[int] = None
        self._database: Optional[str] = None
        self._version: Optional[Dict[str, Any]] = None

        # HTTP client (created on connect). curl_cffi with browser-TLS
        # impersonation, so customer-side WAFs (Cloudflare bot-detection in
        # particular) don't reject us on TLS fingerprint.
        self._client: Optional[cffi_requests.Session] = None
        # One request at a time on the client's single curl handle. The
        # callers' asyncio lock is not enough: a cancelled task releases it
        # while its worker thread is still inside perform(), and libcurl
        # must never see two threads on one handle.
        self._client_lock = threading.Lock()

        # Field cache
        self._fields_cache: Dict[str, Dict[str, Dict[str, Any]]] = {}

        logger.info(f"Initialized OdooJSON2Connection for {parsed.hostname}")

    def _build_headers(self) -> Dict[str, str]:
        """Build HTTP headers for JSON/2 requests.

        Returns:
            Dict with Authorization, Content-Type, and X-Odoo-Database headers
        """
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "odoo-mcp-pro/1.0 (pnl-e5f1; pantalytics.com)",
        }
        if self._database:
            headers["X-Odoo-Database"] = self._database
        return headers

    def _call(self, model: str, method: str, /, **kwargs: Any) -> Any:
        """Make a JSON/2 API call.

        Args:
            model: Odoo model name (e.g., 'res.partner')
            method: ORM method name (e.g., 'search_read')
            **kwargs: Named arguments for the method. Special keys:
                - ids: list of record IDs (for record-level methods)
                - context: dict of context values

        Returns:
            The parsed JSON response (raw, no envelope)

        Raises:
            OdooExecutionError: If model or method is not a plain name
            OdooConnectionError: If the request fails
        """
        client = self._client
        if not client:
            raise OdooConnectionError("Not connected. Call connect() first.")

        _require_plain_name("model", model, _MODEL_NAME)
        _require_plain_name("method", method, _METHOD_NAME)
        url = f"{self._json2_url}/{model}/{method}"

        # Build request body from kwargs, filtering out None values
        body = {k: v for k, v in kwargs.items() if v is not None}

        logger.debug(f"JSON/2 call: POST {url} body={body}")

        try:
            with self._client_lock:
                if client is not self._client:
                    # disconnect() ran while this call waited for the lock.
                    raise OdooConnectionError("Connection was closed. Try again.")
                client.curl_options = curl_options(url)
                response = client.post(url, json=body)
        except (RequestsError, DialRefused) as e:
            msg = str(e).lower()
            if "timeout" in msg or "timed out" in msg:
                raise OdooTimeoutError(
                    f"Request timeout after {self.timeout}s: {model}/{method}"
                ) from None
            plain = odoo_unreachable(self._base_url, msg)
            if plain is not None:
                logger.warning(f"Odoo did not answer {model}/{method}: {e}")
                raise plain from e
            if "resolve" in msg or "connect" in msg:
                raise OdooConnectionError(f"Connection failed: {e}") from e
            raise OdooConnectionError(f"HTTP error: {e}") from e

        # Handle error responses
        if response.status_code == 200:
            return response.json()

        error_msg, error_type = self._parse_error_response(response)
        status = response.status_code

        # Odoo answered with its JSON/2 error envelope (or a 401/403/404/422,
        # which only Odoo sends): it refused the request. Say it the way Odoo
        # does, "<ExceptionClass>: <message>" -- ValidationError, AccessError,
        # MissingError, UserError, or werkzeug's NotFound / UnprocessableEntity
        # for an unknown model, method or argument. See OdooExecutionError.
        if status == 403 and error_type is None:
            # A 403 without Odoo's envelope came from something in front of
            # Odoo (nginx, a WAF), usually an IP allow-list. Reading it as an
            # AccessError told the model it lacked rights it actually has.
            # Never retried: the same request gets the same answer.
            raise OdooExecutionError(
                "Blocked: a firewall or proxy in front of Odoo refused the request "
                "(HTTP 403) before it reached Odoo. If it only lets known IP "
                "addresses through, add the address this MCP server connects from.",
                error_type=BLOCKED,
                status_code=status,
            )
        if status == 401:
            # Kept as-is: the admin layer's connect checks match on these words
            raise OdooExecutionError(
                f"Authentication failed: {error_msg}. Odoo refused the API key; it may "
                "have expired or been revoked. Make a new one in Odoo under "
                "Preferences > Account Security.",
                error_type=error_type,
                status_code=status,
            )
        if error_type is not None or status in (403, 404, 422):
            label = error_type or {403: "AccessError", 404: "NotFound", 422: "UserError"}.get(
                status, "Error"
            )
            raise OdooExecutionError(f"{label}: {error_msg}", error_type=label, status_code=status)
        else:
            # A 5xx with an opaque body means an intermediary (reverse proxy /
            # gateway, e.g. 502/503/504) answered and the request may never have
            # reached Odoo -- a transport failure the caller may retry.
            raise OdooConnectionError(f"Server error ({response.status_code}): {error_msg}")

    def _parse_error_response(self, response: Any) -> tuple[str, str | None]:
        """Extract the error message and the exception class Odoo named.

        JSON/2 error responses carry a structured envelope:
        {
            "name": "exception.class.Name",
            "message": "human-readable message",
            "arguments": [...],
            "context": {},
            "debug": "full traceback"
        }

        Returns the sanitized message plus the short class name from ``name``
        (``odoo.exceptions.ValidationError`` -> ``ValidationError``) when that
        envelope is present (Odoo answered). An opaque body -- a proxy/gateway
        error page -- returns its text and None, so the caller can treat it as
        a transport failure.
        """
        try:
            data = response.json()
        except Exception:
            return ErrorSanitizer.sanitize_message(response.text[:200]), None
        if isinstance(data, dict) and ("message" in data or "name" in data):
            name = str(data.get("name") or "").rsplit(".", 1)[-1]
            return ErrorSanitizer.sanitize_message(str(data.get("message", ""))), name
        return ErrorSanitizer.sanitize_message(response.text[:200]), None

    # --- Connection lifecycle ---

    def connect(self) -> None:
        """Establish connection to Odoo server.

        Creates a curl_cffi session with Chrome TLS impersonation and
        verifies the server is reachable by fetching the version endpoint.

        Raises:
            OdooConnectionError: If connection fails
        """
        if self._connected:
            logger.warning("Already connected to Odoo")
            return

        try:
            self._client = cffi_requests.Session(
                impersonate="chrome",
                timeout=self.timeout,
                # SSRF: the host was SSRF-checked before we got here, but a
                # redirect would re-dial an unchecked target (e.g. cloud
                # metadata). Don't follow them; a real Odoo API base does not
                # redirect its /json/2 calls.
                allow_redirects=False,
                # One curl handle per session. The default gives every thread
                # that touches the session its own handle (TLS state, an idle
                # socket, an eventfd, ~1 MB each) and close() frees only the
                # calling thread's. On a 64-thread executor every cached
                # connection grew to 64 handles until the process ran out of
                # memory (odoo-mcp-pro-admin#754). Calls are serialized by
                # _client_lock, so one handle is all a connection needs.
                use_thread_local_curl=False,
            )

            # Test connection by fetching server version
            self._version = self._fetch_version()
            self._connected = True

            # /web/version returns {"version": ..., "version_info": [...]}
            # while xmlrpc /common.version() returns {"server_version": ...}.
            # Accept either to keep the log useful regardless of source.
            version_str = self._version.get("version") or self._version.get(
                "server_version", "unknown"
            )
            logger.info(f"Connected to Odoo {version_str}")

        except OdooConnectionError:
            self._cleanup_client()
            raise
        except Exception as e:
            self._cleanup_client()
            raise OdooConnectionError(f"Connection failed: {e}") from e

    def _fetch_version(self) -> Dict[str, Any]:
        """Fetch Odoo server version (no auth required).

        Returns:
            Version info dict

        Raises:
            OdooConnectionError: If request fails
        """
        try:
            client = self._client
            if not client:
                raise OdooConnectionError("Connection was closed. Try again.")
            with self._client_lock:
                client.curl_options = curl_options(self._base_url)
                response = client.get(f"{self._base_url}/web/version")
        except (RequestsError, DialRefused) as e:
            raise OdooConnectionError(f"Failed to fetch server version: {e}") from e

        if response.status_code != 200:
            raise OdooConnectionError(
                f"Failed to fetch server version: HTTP {response.status_code}"
            )
        try:
            return response.json()
        except Exception as e:
            raise OdooConnectionError(f"Failed to parse server version response: {e}") from e

    def disconnect(self) -> None:
        """Close connection and cleanup resources."""
        if not self._connected:
            return

        self._cleanup_client()
        self._connected = False
        self._authenticated = False
        self._uid = None
        self._database = None
        self._fields_cache.clear()

        logger.info("Disconnected from Odoo server")

    def _cleanup_client(self) -> None:
        """Close the HTTP client if open.

        Never blocks: a request still running on another thread (its task
        was cancelled) keeps the session alive by reference, and curl frees
        the handle when that request lets go of it. Closing it under that
        request would free memory libcurl is still using.
        """
        client, self._client = self._client, None
        if client is None:
            return
        if not self._client_lock.acquire(blocking=False):
            return
        try:
            client.close()
        except Exception:
            pass
        finally:
            self._client_lock.release()

    def authenticate(self, database: Optional[str] = None) -> None:
        """Authenticate with Odoo using Bearer token.

        For JSON/2, authentication is stateless — the API key is sent
        with every request. This method resolves the database name and
        retrieves the authenticated user's UID via context_get.

        Args:
            database: Database name. If not provided, uses config.database.

        Raises:
            OdooConnectionError: If authentication fails
        """
        if not self._connected:
            raise OdooConnectionError("Not connected. Call connect() first.")

        if not self.config.api_key:
            raise OdooConnectionError("Odoo 19 and later need an API key to connect.")

        # Resolve database (optional for single-db instances like odoo.sh)
        self._database = database or self.config.database

        # Both values travel as HTTP headers, which only carry ASCII (the
        # HTTP client encodes header values as latin-1 and raises an opaque
        # "'latin-1' codec can't encode character" otherwise). A real Odoo
        # API key is plain ASCII, so a non-ASCII secret is almost always a
        # password pasted into the API key field. Say so instead of leaking
        # the codec error (helpdesk ticket 215).
        _reject_non_ascii(
            "API key",
            self.config.api_key,
            "Odoo API keys are plain ASCII, so this is most likely a password. "
            "Create an API key in Odoo (Preferences > Account Security > "
            "New API Key) and use that instead.",
        )
        _reject_non_ascii(
            "database name",
            self._database,
            "Check the database name in your connection settings.",
        )

        # Update client headers now that we have the database
        self._client.headers.update(self._build_headers())

        # Get UID by calling res.users/context_get
        try:
            context = self._call("res.users", "context_get")
            self._uid = context.get("uid")

            if not self._uid:
                raise OdooConnectionError("Authentication failed: could not retrieve user ID")

            self._authenticated = True
            logger.info(
                f"Authenticated via JSON/2 as UID {self._uid} on database '{self._database}'"
            )

        except OdooExecutionError as e:
            # res.users/context_get exists on every Odoo, so a 404 here is Odoo
            # saying it picked no database (its "No database is selected" HTML
            # page), not a missing route. The sentence names no setting: the
            # hosted product calls it something else, and the standalone
            # server adds its own advice (server._standalone_advice).
            if e.status_code != 404:
                raise
            if self._database:
                raise OdooConnectionError(
                    f"Odoo has no database named '{self._database}' at this address."
                ) from None
            raise OdooConnectionError(
                "Odoo could not tell which database to use at this address."
            ) from None
        except OdooConnectionError:
            raise
        except Exception as e:
            raise OdooConnectionError(f"Authentication failed: {e}") from e

    # --- Properties ---

    @property
    def transport_owner(self) -> "OdooJSON2Connection":
        """The object that owns this transport: the connection itself.

        A wrapper that forwards attributes (admin's per-call tracking proxy)
        answers with the wrapped connection, so `tools._common.run_blocking`
        keys one lock per real transport however many wrappers there are.
        """
        return self

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def uid(self) -> Optional[int]:
        return self._uid

    @property
    def database(self) -> Optional[str]:
        return self._database

    # --- Context manager ---

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.disconnect()
        return False

    def __del__(self):
        try:
            if hasattr(self, "_connected") and self._connected:
                self.disconnect()
        except (ValueError, AttributeError, RuntimeError):
            pass
