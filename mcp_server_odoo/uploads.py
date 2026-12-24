# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2025-2026 Pantalytics B.V.
"""Take a file from the client without its bytes passing through the model.

The upload half of MCP's files extension (``io.modelcontextprotocol/files``,
revision 2026-07-28), as Claude documents it at
https://claude.com/docs/connectors/building/files. A tool argument marked
``x-mcp-file`` arrives as a description of the file (id, name, type, size,
digest) and no bytes. The tool answers ``input_required`` with an upload
target per file and an opaque ``requestState``; the client PUTs the bytes to
the target, outside JSON-RPC, and calls the tool again with the same
arguments and the state. Only then does the tool run, with the bytes.

``UploadStore`` is that exchange's memory: the state (who asked, for which
call, which files, until when, used or not) and the bytes that arrived,
behind ``PUT /uploads/{token}``. Like the download store it lives in this
process, so one server process; a state dies with the process, and the
client then gets an error and can try again.

The rules are the client's: the state is opaque, tied to the user, the tool
and its arguments, used once and expired after about an hour; a file is
accepted only whole and at the size announced; the 2xx comes only once it is
stored, and a mismatch on the retry is an error result, never a run.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from . import upload_brand
from .downloads import FILES_EXTENSION, sha256_digest
from .sizes import size_words

UPLOAD_PATH = "/uploads/{token}"
"""Where the client sends a file's bytes, below the server's public address."""

UPLOAD_TTL_SECONDS = 3600
"""How long a request state and its targets live. The docs ask about an hour."""

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
"""Largest file a tool takes; the same cap as binary_field_set and file_get."""

MAX_PENDING_BYTES = 256 * 1024 * 1024
"""All announced files waiting at once. Past it a new upload is refused."""

MAX_PENDING_PER_OWNER = 2 * 25 * 1024 * 1024
"""What one person may have announced and not yet used. Keeps one agent that
asks and never uploads from filling the server's room for everybody."""

MAX_OPEN_PAGES_PER_OWNER = 10
"""Upload pages one person may have open at once. A page's size is unknown
until the file arrives, so pages are counted, not weighed; the bytes still
pass the global cap when they arrive."""

FILE_ARGUMENT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "description": "A file from the chat: the file object the client provides. "
    "A base64 string or a path is not accepted.",
    "x-mcp-file": {"maxSize": MAX_UPLOAD_BYTES},
    "properties": {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "mimeType": {"type": "string"},
        "size": {"type": "integer", "minimum": 0},
        "digest": {
            "type": "object",
            "properties": {
                "algorithm": {"const": "sha-256"},
                "value": {"type": "string"},
            },
            "required": ["algorithm", "value"],
        },
    },
    "required": ["id", "mimeType", "size"],
}
"""The schema of a file argument, with the marker the client looks for."""


class UploadRefused(Exception):
    """The retry does not match what was asked for, or the bytes are wrong.

    ``reason`` is a fixed word a caller can branch on (``already_used``,
    ``not_arrived``); it leads the message when set."""

    def __init__(self, message: str, reason: Optional[str] = None):
        super().__init__(f"{reason}: {message}" if reason else message)
        self.reason = reason


ALREADY_USED = "This upload was already used. Ask for a new link."
NOT_ARRIVED = (
    "The file has not arrived yet. If it is still being sent, wait for it to finish, "
    "then call file_upload again with the same upload_id."
)


@dataclass
class _Expected:
    """One file a state waits for. ``size`` None: dropped on the upload page,
    so its size, name and type are learned when it arrives (up to the cap)."""

    token: str
    file_id: str
    size: Optional[int]
    digest: Optional[str]
    data: Optional[bytes] = None
    name: Optional[str] = None
    mime_type: Optional[str] = None


@dataclass(frozen=True)
class Received:
    """A file as it arrived: the bytes, and what the upload page said about it."""

    data: bytes
    name: Optional[str]
    mime_type: Optional[str]


@dataclass
class _State:
    owner: str
    call: str
    files: List[_Expected]
    expires_at: float
    used: bool = False
    pending: int = field(init=False)

    def __post_init__(self) -> None:
        # A page holds nothing until its file arrives; what arrived counts then.
        self.pending = sum(f.size or 0 for f in self.files)

    @property
    def is_page(self) -> bool:
        return any(f.size is None for f in self.files)


def call_fingerprint(tool: str, arguments: Dict[str, Any]) -> str:
    """One string for a tool and its arguments, to tie a state to its call."""
    canonical = json.dumps([tool, arguments], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def file_digest(file: Dict[str, Any]) -> Optional[str]:
    """The announced SHA-256 (base64url, no padding), when the client sent one."""
    digest = file.get("digest")
    if isinstance(digest, dict) and digest.get("algorithm") == "sha-256":
        value = digest.get("value")
        return value if isinstance(value, str) and value else None
    return None


class UploadStore:
    """Request states and the bytes sent for them, each behind an unguessable URL."""

    def __init__(
        self,
        public_url: str,
        *,
        ttl_seconds: int = UPLOAD_TTL_SECONDS,
        max_pending_bytes: int = MAX_PENDING_BYTES,
        max_pending_per_owner: int = MAX_PENDING_PER_OWNER,
        clock: Callable[[], float] = time.time,
    ):
        if not public_url or not public_url.startswith(("https://", "http://")):
            raise ValueError("public_url must be the server's http(s) address")
        self.public_url = public_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.max_pending_bytes = max_pending_bytes
        self.max_pending_per_owner = max_pending_per_owner
        self._clock = clock
        self._states: Dict[str, _State] = {}
        self._targets: Dict[str, _Expected] = {}
        self._spent: Dict[str, float] = {}  # used states, until they would have expired

    def ask(self, owner: str, call: str, files: List[Dict[str, Any]]) -> tuple:
        """Open a state for ``files``. Returns (request_state, upload targets)."""
        self._expire()
        expected = [
            _Expected(
                token=secrets.token_urlsafe(32),
                file_id=str(f["id"]),
                size=None if f.get("size") is None else int(f["size"]),
                digest=file_digest(f),
            )
            for f in files
        ]
        state = _State(owner, call, expected, self._clock() + self.ttl_seconds)
        # Asking again for the same call replaces the earlier ask: a retry
        # loop holds one reservation, not one per attempt.
        for state_id in [k for k, v in self._states.items() if (v.owner, v.call) == (owner, call)]:
            self._drop(state_id)
        mine = [s for s in self._states.values() if s.owner == owner]
        if state.is_page:
            if sum(1 for s in mine if s.is_page) >= MAX_OPEN_PAGES_PER_OWNER:
                raise UploadRefused(
                    "You have too many upload pages open; finish or wait for them before a new one"
                )
        elif sum(s.pending for s in mine) + state.pending > self.max_pending_per_owner:
            raise UploadRefused(
                "You have too many uploads waiting; finish or wait for them before a new one"
            )
        held = sum(s.pending for s in self._states.values() if not s.used)
        if held + state.pending > self.max_pending_bytes:
            raise UploadRefused("The server is taking in too many files right now; try again")
        state_id = secrets.token_urlsafe(32)
        self._states[state_id] = state
        for target in expected:
            self._targets[target.token] = target
        targets = [
            {
                "fileId": target.file_id,
                "url": f"{self.public_url}{UPLOAD_PATH.format(token=target.token)}",
                "headers": {"Content-Type": f.get("mimeType") or "application/octet-stream"},
                "credentials": "omit",
            }
            for target, f in zip(expected, files, strict=True)
        ]
        return state_id, targets

    def ask_page(self, owner: str, call: str) -> tuple:
        """Open a state for one file a person drops on the upload page.

        Nothing is known about the file yet, so it is held at the cap until
        it arrives. Returns (request_state, page URL).
        """
        state_id, targets = self.ask(owner, call, [{"id": "page", "size": None}])
        return state_id, targets[0]["url"]

    def expected_size(self, token: str) -> Optional[int]:
        """The most bytes ``token`` takes, or None when it takes nothing (any more)."""
        self._expire()
        target = self._targets.get(token)
        if target is None or target.data is not None:
            return None
        return MAX_UPLOAD_BYTES if target.size is None else target.size

    def received(self, token: str) -> bool:
        """Whether ``token``'s file has arrived already."""
        target = self._targets.get(token)
        return target is not None and target.data is not None

    def receive(
        self,
        token: str,
        data: bytes,
        *,
        name: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> Optional[str]:
        """Keep the bytes sent to ``token``. Returns None, or why they were refused."""
        self._expire()
        target = self._targets.get(token)
        if target is None:
            return "unknown"
        if target.data is not None:
            return "already received"
        if target.size is None:
            if not data:
                return "the file is empty"
            if len(data) > MAX_UPLOAD_BYTES:
                return f"the file is over {size_words(MAX_UPLOAD_BYTES)}"
        elif len(data) != target.size:
            return f"expected {target.size} bytes, got {len(data)}"
        if target.size is None:
            held = sum(s.pending for s in self._states.values() if not s.used)
            if held + len(data) > self.max_pending_bytes:
                return "the server is taking in too many files right now; try again"
            for state in self._states.values():
                if target in state.files:
                    state.pending += len(data)
        target.data = data
        target.name = name
        target.mime_type = mime_type
        return None

    def take(self, state_id: str, owner: str, call: str) -> Dict[str, bytes]:
        """The files of a state, once, for the call and the person it was made for."""
        return {k: v.data for k, v in self.take_received(state_id, owner, call).items()}

    def take_received(self, state_id: str, owner: str, call: str) -> Dict[str, Received]:
        """``take``, with the name and type the upload page reported.

        A file that has not arrived yet leaves the state open: the person may
        still be dropping it on the page, so the AI can ask again later. A
        file that arrived wrong (digest) ends the state.
        """
        self._expire()
        state = self._states.get(state_id)
        if state is None and state_id in self._spent:
            raise UploadRefused(ALREADY_USED, "already_used")
        if state is None:
            raise UploadRefused("This upload has expired or does not exist; call the tool again")
        if state.used:
            raise UploadRefused(ALREADY_USED, "already_used")
        if state.owner != owner or state.call != call:
            raise UploadRefused("This upload belongs to another call")
        waiting = [t.file_id for t in state.files if t.data is None]
        if waiting:
            raise UploadRefused(NOT_ARRIVED, "not_arrived")
        state.used = True
        self._spent[state_id] = state.expires_at
        files: Dict[str, Received] = {}
        try:
            for target in state.files:
                if target.digest and sha256_digest(target.data) != target.digest:
                    raise UploadRefused(f"File {target.file_id} does not match its digest")
                files[target.file_id] = Received(target.data, target.name, target.mime_type)
        finally:
            self._drop(state_id)
        return files

    def _expire(self) -> None:
        now = self._clock()
        for state_id in [s for s, st in self._states.items() if st.expires_at <= now]:
            self._drop(state_id)
        for state_id in [s for s, until in self._spent.items() if until <= now]:
            del self._spent[state_id]

    def _drop(self, state_id: str) -> None:
        state = self._states.pop(state_id, None)
        if state is not None:
            for target in state.files:
                self._targets.pop(target.token, None)


_PAGE = Path(__file__).with_name("upload_page.html")

_PAGE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "font-src data:; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
}


def upload_route(store: UploadStore) -> Route:
    """``/uploads/{token}``: ``GET`` is the page a person drops a file on,
    ``PUT`` takes the bytes of one file, whole, once (the page sends its
    file the same way, with its name in ``X-File-Name``).

    Given an ``upload_s3.S3UploadStore`` it is the bucket's route instead
    (``upload_s3_routes``): the same address, the page and its signing calls
    below it, and no bytes through this process."""
    if getattr(store, "object_storage", False):
        from .upload_s3_routes import s3_upload_route

        return s3_upload_route(store)  # type: ignore[arg-type]

    async def handle(request: Request) -> Response:
        token = request.path_params["token"]
        limit = store.expected_size(token)
        if request.method == "GET":
            gone = "This upload link has expired, was used already, or does not exist."
            body = _PAGE.read_text(encoding="utf-8").replace(
                "{{STATE}}", "open" if limit is not None else "gone"
            )
            body = body.replace("{{GONE}}", gone).replace("{{MAX_BYTES}}", str(MAX_UPLOAD_BYTES))
            body = upload_brand.apply(body)
            return HTMLResponse(body, headers=_PAGE_HEADERS)
        if limit is None:
            if store.received(token):
                return Response("This link has taken its file already.", 409)
            return Response("This upload link has expired or does not exist.", 404)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > limit:
                return Response(f"More than the {limit} bytes this link takes.", 413)
        name = unquote(request.headers.get("x-file-name", ""))[:255] or None
        mime = request.headers.get("content-type", "").split(";")[0].strip() or None
        refused = store.receive(token, bytes(body), name=name, mime_type=mime)
        if refused:
            return Response(f"Upload refused: {refused}.", 409 if "already" in refused else 400)
        return Response(status_code=204)

    from .downloads import redact_download_tokens

    redact_download_tokens("uvicorn.access")
    return Route(UPLOAD_PATH, handle, methods=["GET", "PUT"], name="upload")


def client_accepts_uploads(ctx: Any) -> bool:
    """Whether this call's client declared the files extension's ``upload``."""
    if ctx is None:
        return False
    try:
        capabilities = ctx.client_capabilities
    except Exception:
        return False
    extensions = getattr(capabilities, "extensions", None) if capabilities else None
    settings = extensions.get(FILES_EXTENSION) if isinstance(extensions, dict) else None
    return isinstance(settings, dict) and "upload" in settings


def upload_meta(targets: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``_meta`` of an upload request."""
    return {FILES_EXTENSION: {"uploads": targets}}
