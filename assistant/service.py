"""UI-agnostic service: the wiring LectureAssistantApp does, without Textual.

Owns the WorkspaceManager, IndexPipeline, AudioPipeline, FileIngestion,
RAGPipeline, providers, scope and the pending-question queue. Frontends (the
FastAPI server) call the public methods and subscribe to events with
``add_listener``.

Events are plain dicts. They match the WebSocket messages of
docs/api-contract.md, plus one internal marker ``{"type": "state_changed"}``
that tells the listener to push a fresh State. Listeners are called from
worker threads (index thread, question worker, request threads) and must not
block.

Heavy modules (indexer, audio, file_ingest: chromadb, sentence-transformers,
faster-whisper) are imported only inside ``build_default_service``, so this
module and the tests that use fakes import without them.
"""
from __future__ import annotations

import logging
import re
import shutil
import socket
import ssl
import threading
import time
import uuid
from collections import namedtuple
from dataclasses import dataclass
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any, BinaryIO, Callable, Optional
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlsplit

from assistant.config import LLM_MODEL_FILE, ROOT
from assistant.model_provider import (
    AgnesAPIProvider, LocalGGUFProvider, ModelProvider, RAGCancelled,
)
from assistant.rag import RAGPipeline
from assistant.settings import (
    PLACEHOLDER_API_KEY, SETTINGS_FILE, EffectiveSettings, SettingsStore,
    SettingsValueError, has_real_api_key,
)
from assistant.workspace import WorkspaceManager

logger = logging.getLogger(__name__)

UPLOADS_DIR = ROOT / "uploads"
PROVIDER_ORDER = ("local", "api")
API_TEST_TIMEOUT = 6.0    # socket timeout, see "Model status" in docs/api-contract.md
API_TEST_DEADLINE = 7.0   # wall-clock cap (DNS lookups ignore the socket timeout)
CHAT_SUFFIX = "/chat/completions"
_LOCAL_MODEL_WARNING = "LLM model not found"            # from validate_environment()
_PROVIDER_WARNING = "Model providers could not be created"

PendingItem = namedtuple("PendingItem", ["id", "text", "ws_ids"])

Event = dict[str, Any]
Listener = Callable[[Event], None]


# ── errors ────────────────────────────────────────────────────────────

class ServiceError(Exception):
    """Base class. The server maps subclasses to HTTP status codes."""


class NotFoundError(ServiceError):
    pass


class ConflictError(ServiceError):
    pass


class BadRequestError(ServiceError):
    pass


class UnsupportedFileError(ServiceError):
    pass


class InvalidValueError(ServiceError):
    """A submitted value is invalid (HTTP 422). Never contains the value."""


# ── pure helpers ──────────────────────────────────────────────────────
# has_real_api_key and PLACEHOLDER_API_KEY live in assistant.settings and are
# re-exported here.

class RealKeyAgnesProvider(AgnesAPIProvider):
    """AgnesAPIProvider that only reports available with a real API key.

    The stock provider says available for any non-empty key, and config
    defaults the key to the placeholder "yourkey". ``apply`` swaps key,
    endpoint and model on the running provider (saved API settings).
    """

    def __init__(self, api_key: str = "", model: str = "") -> None:
        super().__init__(api_key=api_key, model=model)
        self._apply_lock = threading.Lock()

    def apply(self, key: str, endpoint: str, model: str) -> None:
        """Use these values from the next request on. ``key`` may be empty."""
        with self._apply_lock:
            self.api_key = key or ""
            self.endpoint = endpoint
            self.model = model

    def is_available(self) -> bool:
        return has_real_api_key(self.api_key)

    def generate(self, prompt: str, cancel_event: Optional[threading.Event] = None):
        # Take one consistent (key, endpoint, model) snapshot, so a save that
        # lands during the call cannot send an old key to a new endpoint.
        with self._apply_lock:
            key, endpoint, model = self.api_key, self.endpoint, self.model
        snapshot = AgnesAPIProvider(api_key=key, model=model)
        snapshot.api_key = key
        snapshot.model = model
        snapshot.endpoint = endpoint
        yield from snapshot.generate(prompt, cancel_event)


# ── API connection test ───────────────────────────────────────────────

@dataclass(frozen=True)
class ApiTestResult:
    """Outcome of one connection test, already mapped to a ProviderStatus.

    ``tested`` is False when no request was sent (endpoint shape unknown).
    The texts never contain the API key.
    """

    state: str       # "ready" | "unverified" | "error"
    title: str
    detail: str
    tested: bool = True


class _RedirectBlocked(Exception):
    """The server answered with a redirect. It is not followed."""


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """Refuse every redirect, so the Authorization header never reaches
    another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise _RedirectBlocked(code)


def _make_opener() -> urlrequest.OpenerDirector:
    # Same proxy and certificate defaults as the provider's urlopen call;
    # _NoRedirect replaces the stock redirect handler.
    return urlrequest.build_opener(_NoRedirect())


def models_url(endpoint: str) -> Optional[str]:
    """Model-list URL for a chat-completions endpoint, else None."""
    if not endpoint.endswith(CHAT_SUFFIX):
        return None
    url = endpoint[: -len(CHAT_SUFFIX)] + "/models"
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return url


def _host_label(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or "the server"
        return f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        return "the server"


def _unreachable(why: str, host: str) -> ApiTestResult:
    return ApiTestResult(
        "error", "Cannot reach server",
        f"Could not reach {host}: {why}. Check your internet connection and "
        "the endpoint in the API settings, then press Re-check.",
    )


def _result_for_http(code: int, host: str) -> ApiTestResult:
    if code == 200:
        return ApiTestResult(
            "ready", "Connected", f"{host} accepted the API key.")
    if code in (401, 403):
        return ApiTestResult(
            "error", "Key rejected",
            f"{host} rejected the API key (HTTP {code}). Enter a valid key in "
            "the API settings.",
        )
    if 500 <= code <= 599:
        return ApiTestResult(
            "error", "Server error",
            f"{host} reported an error (HTTP {code}). Try again later with "
            "Re-check, or check the endpoint in the API settings.",
        )
    if 300 <= code <= 399:
        return _unreachable("it redirected the request to another address, "
                            "which is not followed", host)
    if code in (404, 405):
        return ApiTestResult(
            "unverified", "Key saved, could not test",
            f"{host} has no model list to check the key against (HTTP {code}). "
            "The key is saved and will be used when you ask a question.",
        )
    return ApiTestResult(
        "unverified", "Key saved, could not test",
        f"{host} answered the test with HTTP {code}, so the key could not be "
        "checked. It is saved and will be used when you ask a question.",
    )


def _probe(url: str, api_key: str, opener: Any) -> ApiTestResult:
    """One GET of the model list. Never raises, never echoes the key."""
    host = _host_label(url)
    try:
        req = urlrequest.Request(
            url, method="GET",
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        )
        with opener.open(req, timeout=API_TEST_TIMEOUT) as resp:
            code = int(getattr(resp, "status", None) or resp.getcode())
        return _result_for_http(code, host)
    except urlerror.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        return _result_for_http(code, host)
    except _RedirectBlocked:
        return _result_for_http(302, host)
    except urlerror.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return _unreachable("the request timed out", host)
        if isinstance(reason, socket.gaierror):
            return _unreachable("the host name was not found", host)
        if isinstance(reason, ssl.SSLError):
            return _unreachable("the secure connection (TLS) failed", host)
        if isinstance(reason, ConnectionRefusedError):
            return _unreachable("the connection was refused", host)
        return _unreachable("the connection failed", host)
    except (TimeoutError, socket.timeout):
        return _unreachable("the request timed out", host)
    except ssl.SSLError:
        return _unreachable("the secure connection (TLS) failed", host)
    except Exception as exc:  # anything else: report the class only
        logger.warning("API connection test failed (%s)", type(exc).__name__)
        return _unreachable("the connection failed", host)


def check_api_connection(
    endpoint: str,
    api_key: str,
    *,
    opener: Any = None,
    deadline: float = API_TEST_DEADLINE,
) -> ApiTestResult:
    """Check the key with ``GET <models URL>``. Tests inject a fake instead.

    Bearer auth, 6 s socket timeout, no redirects. A wall-clock ``deadline``
    covers what the socket timeout does not (DNS lookup, slow trickle).
    """
    url = models_url(endpoint)
    if url is None:
        return ApiTestResult(
            "unverified", "Key saved, could not test",
            "The endpoint does not end in /chat/completions, so there is no "
            "model list URL to test the key against. The key is saved and "
            "will be used when you ask a question.",
            tested=False,
        )
    box: list[ApiTestResult] = []
    use = opener if opener is not None else _make_opener()
    worker = threading.Thread(
        target=lambda: box.append(_probe(url, api_key, use)),
        daemon=True, name="api-probe",
    )
    worker.start()
    worker.join(deadline)
    if box:
        return box[0]
    return _unreachable("the request timed out", _host_label(url))


# ── provider status (no I/O beyond one stat call) ─────────────────────

def local_status(path: Path) -> dict:
    exists = path.exists()
    return {
        "name": "local",
        "state": "ready" if exists else "missing",
        "available": exists,
        "title": "Ready" if exists else "Model file not found",
        "detail": (
            f"The local model file was found at {path}." if exists else
            f"No GGUF file at {path}. Put one there, then press Re-check."
        ),
        "checkedAt": None,
    }


def api_status(eff: EffectiveSettings, cached: Optional["_CachedTest"]) -> dict:
    """ProviderStatus for the API provider from settings and the cached test."""
    base = {"name": "api", "checkedAt": None}
    if not eff.has_key:
        return {
            **base, "state": "unconfigured", "available": False,
            "title": "No API key",
            "detail": "No API key is set. Enter your key in the API settings, "
                      "or set the AGNES_API_KEY environment variable.",
        }
    if cached is None or cached.fingerprint != eff.fingerprint:
        return {
            **base, "state": "unverified", "available": True,
            "title": "Key saved, not tested",
            "detail": "An API key is set but the connection has not been "
                      "tested yet. Press Re-check to test it.",
        }
    res = cached.result
    return {
        **base, "state": res.state, "available": res.state != "error",
        "title": res.title, "detail": res.detail,
        "checkedAt": cached.checked_at if res.tested else None,
    }


@dataclass(frozen=True)
class _CachedTest:
    fingerprint: str          # EffectiveSettings.fingerprint when it ran
    result: ApiTestResult
    checked_at: float         # epoch seconds


def merge_source(current: str, entry_source: str) -> str:
    """Workspace.source after a chunk from ``entry_source`` was indexed."""
    if entry_source == "live":
        return "both" if current in ("file", "both") else "live"
    if entry_source.startswith("file:"):
        return "both" if current in ("live", "both") else "file"
    return current


_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"}
_RESERVED_NAMES |= {f"COM{i}" for i in range(1, 10)}
_RESERVED_NAMES |= {f"LPT{i}" for i in range(1, 10)}
_UNSAFE_CHARS = re.compile(r"[^\w\-. ()]")
_UPLOAD_DIR_RE = re.compile(r"[0-9a-f]{32}")


def sanitize_upload_name(raw: Optional[str], supported: set[str]) -> str:
    """Reduce a client-supplied filename to a safe basename.

    Drops any directory part (both / and \\ separators), replaces unsafe
    characters, avoids Windows device names and lowercases the extension.
    Raises UnsupportedFileError if the extension is not in ``supported``.
    """
    name = PureWindowsPath(raw or "").name
    ext = PurePath(name).suffix.lower()
    if ext not in supported:
        shown = ext or "(none)"
        allowed = ", ".join(sorted(supported))
        raise UnsupportedFileError(
            f"Unsupported file type {shown}. Supported: {allowed}"
        )
    stem = name[: len(name) - len(ext)]
    stem = _UNSAFE_CHARS.sub("_", stem).strip(" .")[:100].strip(" .")
    if not stem:
        stem = "upload"
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    return stem + ext


def _fmt_hms(t: float) -> str:
    """Same formatting as the TUI: divmod over the raw value."""
    mins, secs = divmod(int(t), 60)
    hours, mins = divmod(mins, 60)
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def export_filename(name: str) -> str:
    """Download name, built like the TUI's export file name."""
    safe = "".join(c for c in name if c.isalnum() or c in " -_").strip()
    return f"{safe or 'transcript'}.md"


def render_export(name: str, log: list[dict]) -> str:
    """Markdown text identical to what the TUI's /export writes."""
    parts = [f"# {name}\n\n", f"Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"]
    for entry in log:
        parts.append(f"**[{_fmt_hms(entry.get('t', 0))}]** {entry['text']}\n\n")
    return "".join(parts)


def _entry_dict(entry: dict) -> dict:
    return {
        "text": entry.get("text", ""),
        "t": entry.get("t", 0),
        "source": entry.get("source", ""),
    }


@dataclass
class _IngestJob:
    workspace_id: str
    file: str
    directory: Path
    chunks: int = 0
    starting: bool = True       # still inside upload_file's start-up wait
    ended: bool = False
    last_activity: float = 0.0  # monotonic; ingestion end or last indexed chunk


# ── service ───────────────────────────────────────────────────────────

class ReZoneService:
    """Orchestrates the assistant core for any frontend."""

    # Seconds of quiet (after ingestion ends and the index queue is empty)
    # before the "finished" event is sent. A file that yielded no chunks waits
    # longer, because the last chunk may still be inside the embedder.
    INGEST_SETTLE = 1.0
    INGEST_EMPTY_SETTLE = 5.0

    def __init__(
        self,
        *,
        indexer_factory: Callable[[Callable], Any],
        audio_factory: Callable[[Any, Callable], Any],
        file_ingest_factory: Callable[[Any, Callable], Any],
        providers_factory: Callable[[], dict[str, ModelProvider]],
        ws_manager: Optional[WorkspaceManager] = None,
        warnings_provider: Optional[Callable[[], list[str]]] = None,
        uploads_dir: Optional[Path] = None,
        settings: Optional[SettingsStore] = None,
        api_tester: Optional[Callable[[str, str], ApiTestResult]] = None,
        local_model_path: Optional[Path] = None,
    ) -> None:
        self.ws_manager = ws_manager or WorkspaceManager()
        self._indexer_factory = indexer_factory
        self._audio_factory = audio_factory
        self._file_ingest_factory = file_ingest_factory
        self._providers_factory = providers_factory
        self._warnings_provider = warnings_provider or (lambda: [])
        self._uploads_dir = Path(uploads_dir) if uploads_dir else UPLOADS_DIR
        # In-memory store unless one is given: nothing touches settings.json.
        self._settings = settings if settings is not None else SettingsStore()
        self._api_tester = api_tester or check_api_connection
        self._local_model_path = Path(local_model_path or LLM_MODEL_FILE)
        # Last connection test, keyed by a digest of key+endpoint+model, so a
        # change to any of them makes it stale (see api_status).
        self._api_cache: Optional[_CachedTest] = None
        self._cache_lock = threading.Lock()
        self._install_lock = threading.Lock()   # one provider re-creation at a time

        self.indexer: Any = None
        self.audio: Any = None
        self.file_ingest: Any = None
        self.rag: Optional[RAGPipeline] = None
        self._providers: dict[str, ModelProvider] = {}
        self._active_provider_name = "local"
        self.warnings: list[str] = []

        self._lock = threading.RLock()        # question state, scope, provider
        self._audio_lock = threading.Lock()   # serializes mic start/stop
        self._upload_lock = threading.Lock()  # one upload at a time
        self._listeners: list[Listener] = []

        self._scope_ids: list[str] = []
        self._pending: list[PendingItem] = []
        self._processing: Optional[PendingItem] = None
        self._cancel_event: Optional[threading.Event] = None
        self._worker: Optional[threading.Thread] = None

        self._ingest_job: Optional[_IngestJob] = None

        self.ready = False                    # start() finished successfully
        self.start_error: Optional[str] = None
        self._loaded = False     # workspace metadata was read; safe to write back
        self._closing = False
        self._shutdown_done = False

    # ── events ────────────────────────────────────────────────────

    def add_listener(self, fn: Listener) -> None:
        self._listeners = [*self._listeners, fn]

    def remove_listener(self, fn: Listener) -> None:
        self._listeners = [f for f in self._listeners if f is not fn]

    def _emit(self, event: Event) -> None:
        for fn in self._listeners:
            try:
                fn(event)
            except Exception:
                logger.exception("service listener failed")

    def _state_changed(self) -> None:
        self._emit({"type": "state_changed"})

    def _system(self, level: str, text: str) -> None:
        self._emit({"type": "system", "level": level, "text": text})

    # ── lifecycle ─────────────────────────────────────────────────

    def start(self) -> None:
        """Load models and workspaces. Slow (embedding model): run in a thread.

        On failure, ``start_error`` is set and the exception is re-raised.
        """
        try:
            self._start()
        except Exception as exc:
            self.start_error = str(exc) or type(exc).__name__
            raise
        self.ready = True
        self._start_background_test()

    def _start(self) -> None:
        self._uploads_dir.mkdir(parents=True, exist_ok=True)
        self._clean_uploads_dir()

        self.ws_manager.from_disk()
        self._loaded = True
        # The local provider status replaces this warning and stays correct
        # after a refresh, so it is not reported here (see api-contract.md).
        self.warnings = [
            w for w in self._warnings_provider()
            if not w.startswith(_LOCAL_MODEL_WARNING)
        ]

        self.indexer = self._indexer_factory(self._on_chunk_indexed)
        self.indexer.start()
        self.file_ingest = self._file_ingest_factory(
            self.indexer.queue, self._get_active_ws_id
        )
        self.audio = self._audio_factory(
            self.indexer.queue, self._get_active_ws_id
        )

        try:
            self._install_providers(self._providers_factory())
        except Exception as exc:
            logger.exception("could not create model providers")
            self._providers = {}
            self.rag = None
            self._set_provider_warning(exc)

    def _install_providers(self, providers: dict[str, ModelProvider]) -> None:
        """Adopt ``providers``: sync API settings, pick the active one, build
        the RAG pipeline. Raises if there is nothing to use."""
        if not providers:
            raise RuntimeError("no model providers were returned")
        self._apply_api_settings(providers)
        statuses = {s["name"]: s for s in self._provider_statuses()}
        if "local" in providers and statuses["local"]["available"]:
            active = "local"
        elif "api" in providers and statuses["api"]["available"]:
            active = "api"
        else:
            active = "local" if "local" in providers else next(iter(providers))
        rag = RAGPipeline(self.indexer, providers[active])
        with self._lock:
            self._providers = providers
            self._active_provider_name = active
            self.rag = rag

    def _set_provider_warning(self, exc: Optional[BaseException]) -> None:
        """Replace the "providers could not be created" warning (None removes it)."""
        kept = [w for w in self.warnings if not w.startswith(_PROVIDER_WARNING)]
        if exc is not None:
            kept.append(f"{_PROVIDER_WARNING}: {exc}")
        self.warnings = kept

    def shutdown(self) -> None:
        """Cancel work, stop audio and indexer, persist workspaces. Idempotent."""
        if self._shutdown_done:
            return
        self._shutdown_done = True

        with self._lock:
            self._closing = True
            self._pending.clear()
            if self._processing is not None and self._cancel_event is not None:
                self._cancel_event.set()
            worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.0)

        if self.audio is not None:
            # A background start may be loading models; do not wait forever.
            got = self._audio_lock.acquire(timeout=10.0)
            try:
                self.audio.stop()
            except Exception:
                logger.exception("audio stop failed")
            finally:
                if got:
                    self._audio_lock.release()

        if self.indexer is not None:
            try:
                self.indexer.stop()
            except Exception:
                logger.exception("indexer stop failed")

        self._persist()
        self._clean_uploads_dir()

    def _persist(self) -> None:
        """Write workspace metadata. Skipped until it was read (see start()),
        so a failed start cannot overwrite metadata.json with an empty set."""
        if not self._loaded:
            return
        try:
            self.ws_manager.to_disk()
        except Exception:
            logger.exception("could not persist workspaces")

    def _clean_uploads_dir(self) -> None:
        """Remove per-upload directories left behind (our 32-hex names only)."""
        try:
            for child in self._uploads_dir.iterdir():
                if child.is_dir() and _UPLOAD_DIR_RE.fullmatch(child.name):
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass

    # ── helpers ───────────────────────────────────────────────────

    def _get_active_ws_id(self) -> Optional[str]:
        ws = self.ws_manager.active_workspace
        return ws.id if ws else None

    def _require_workspace(self, ws_id: str):
        ws = self.ws_manager.workspaces.get(ws_id)
        if ws is None:
            raise NotFoundError(f"Workspace not found: {ws_id}")
        return ws

    @staticmethod
    def _ws_dict(ws) -> dict:
        return {
            "id": ws.id,
            "name": ws.name,
            "createdAt": ws.created_at,
            "source": ws.source,
            "chunkCount": ws.chunk_count,
        }

    @property
    def recording(self) -> bool:
        return bool(self.audio is not None and self.audio.is_recording)

    def _get_scope_ids(self) -> tuple[list[str], dict[str, str]]:
        """Resolve the current scope to (ws_ids, name_map), as the TUI does."""
        snapshot = dict(self.ws_manager.workspaces)
        if self._scope_ids:
            ws_ids = list(self._scope_ids)
        else:
            active = self.ws_manager.active_workspace
            if not active:
                return [], {}
            ws_ids = [active.id]
        ws_ids = [w for w in ws_ids if w in snapshot]
        return ws_ids, {w: snapshot[w].name for w in ws_ids}

    # ── state ─────────────────────────────────────────────────────

    def _provider_statuses(self) -> list[dict]:
        """ProviderStatus for local and api. No network I/O: one stat call,
        the in-memory settings and the cached connection test."""
        with self._cache_lock:
            cached = self._api_cache
        return [
            local_status(self._local_model_path),
            api_status(self._settings.effective(), cached),
        ]

    def _status_map(self) -> dict[str, dict]:
        return {s["name"]: s for s in self._provider_statuses()}

    def _api_config(self, eff: Optional[EffectiveSettings] = None) -> dict:
        eff = eff or self._settings.effective()
        return {
            "endpoint": eff.endpoint,
            "model": eff.model,
            "hasKey": eff.has_key,
            "keyHint": eff.key_hint,
            "keySource": eff.key_source,
        }

    def _model_info(self) -> Optional[dict]:
        """ModelInfo, or None when no provider could be created.

        ``available`` may be empty (providers exist but none is usable).
        """
        providers = self._providers
        rag = self.rag
        if rag is None or not providers:
            return None
        statuses = self._provider_statuses()
        available = [
            s["name"] for s in statuses
            if s["available"] and s["name"] in providers
        ]
        active = self._active_provider_name
        provider = providers.get(active) or rag.provider
        return {
            "active": active,
            "label": provider.label,
            "available": available,
            "providers": statuses,
            "apiConfig": self._api_config(),
        }

    def _file_progress(self) -> Optional[dict]:
        ingest = self.file_ingest
        if ingest is None or not ingest.is_running:
            return None
        job = self._ingest_job
        name = ingest.current_file or (job.file if job else "")
        return {"file": name, "progress": float(ingest.progress)}

    def get_state(self) -> dict:
        mgr = self.ws_manager
        workspaces = list(mgr.workspaces.values())
        active = mgr.active_workspace
        with self._lock:
            scope = [w for w in self._scope_ids if w in mgr.workspaces]
            processing = self._processing is not None
            queue = [{"text": it.text} for it in self._pending]
        return {
            "workspaces": [self._ws_dict(w) for w in workspaces],
            "activeId": active.id if active else None,
            "scopeIds": scope,
            "recording": self.recording,
            "processing": processing,
            "queue": queue,
            "model": self._model_info(),
            "fileProgress": self._file_progress(),
            "warnings": self._warnings(),
        }

    def _warnings(self) -> list[str]:
        """Startup warnings, plus a transient note while models load or after
        a failed start, so the UI can tell that from an empty install."""
        if self.start_error:
            return [f"Startup failed: {self.start_error}", *self.warnings]
        if not self.ready:
            return ["Starting up: loading models...", *self.warnings]
        return list(self.warnings)

    def tick(self) -> bool:
        """Periodic housekeeping. Returns True while the UI needs live state
        (recording, answering or ingesting)."""
        self._check_ingest()
        with self._lock:
            busy = self._processing is not None or self._ingest_job is not None
        return busy or self.recording or bool(
            self.file_ingest is not None and self.file_ingest.is_running
        )

    # ── workspaces ────────────────────────────────────────────────

    def create_workspace(self, name: str) -> dict:
        """Create, activate and start recording (TUI /new)."""
        ws = self.ws_manager.create(name.strip())
        try:
            self.indexer.get_or_create_collection(ws.id)
        except Exception:
            logger.exception("could not create collection for %s", ws.id)
        self._persist()
        if not self.recording:
            self._start_recording_async()
        self._state_changed()
        return self._ws_dict(ws)

    def activate_workspace(self, ws_id: str) -> None:
        try:
            self.ws_manager.switch(ws_id)
        except KeyError:
            raise NotFoundError(f"Workspace not found: {ws_id}") from None
        self._persist()
        self._state_changed()

    def rename_workspace(self, ws_id: str, new_name: str) -> dict:
        new_name = new_name.strip()
        try:
            self.ws_manager.rename(ws_id, new_name)
        except KeyError:
            raise NotFoundError(f"Workspace not found: {ws_id}") from None
        except ValueError as exc:
            raise ConflictError(str(exc)) from None
        self._persist()
        self._state_changed()
        return self._ws_dict(self.ws_manager.workspaces[ws_id])

    def delete_workspace(self, ws_id: str) -> None:
        self._require_workspace(ws_id)
        with self._lock:
            self._scope_ids = [w for w in self._scope_ids if w != ws_id]
        self.indexer.delete_collection(ws_id)
        try:
            self.ws_manager.delete(ws_id)
        except KeyError:
            raise NotFoundError(f"Workspace not found: {ws_id}") from None
        self._persist()
        self._state_changed()

    def get_transcript(self, ws_id: str) -> list[dict]:
        self._require_workspace(ws_id)
        return [_entry_dict(e) for e in self.ws_manager.get_transcript_log(ws_id)]

    def export_markdown(self, ws_id: str) -> tuple[str, str]:
        """(download file name, markdown text). 404 if there is nothing to export."""
        ws = self._require_workspace(ws_id)
        log = self.ws_manager.get_transcript_log(ws_id)
        if not log:
            raise NotFoundError("No transcript to export.")
        return export_filename(ws.name), render_export(ws.name, log)

    # ── recording ─────────────────────────────────────────────────

    def set_recording(self, on: bool) -> None:
        if on:
            if self.ws_manager.active_workspace is None:
                raise ConflictError("No workspace. Create one first.")
            try:
                self._start_recording()
            except Exception as exc:
                logger.exception("could not start recording")
                raise ServiceError(f"Could not start recording: {exc}") from exc
        else:
            self._stop_recording()
        self._state_changed()

    def _start_recording(self) -> None:
        with self._audio_lock:
            if self._closing or self.audio.is_recording:
                return
            try:
                self.audio.start()
            except Exception:
                try:  # start() sets state before opening the mic; undo it
                    self.audio.stop()
                except Exception:
                    logger.exception("audio cleanup after failed start")
                raise
        self._state_changed()

    def _stop_recording(self) -> None:
        with self._audio_lock:
            if self.audio.is_recording:
                self.audio.stop()
        self._state_changed()

    def _start_recording_async(self) -> None:
        """Load VAD/Whisper and open the mic off the request thread."""
        def run() -> None:
            try:
                self._start_recording()
            except Exception as exc:
                logger.exception("could not start recording")
                self._system("error", f"Could not start recording: {exc}")
                self._state_changed()

        threading.Thread(target=run, daemon=True, name="audio-start").start()

    # ── scope and model ───────────────────────────────────────────

    def set_scope(self, ids: Optional[list[str]] = None, all_: bool = False) -> None:
        with self._lock:
            if all_:
                self._scope_ids = list(self.ws_manager.workspaces.keys())
            else:
                ids = list(dict.fromkeys(ids or []))
                for ws_id in ids:
                    self._require_workspace(ws_id)
                self._scope_ids = ids
        self._state_changed()

    def _status_for(self, name: str, provider: ModelProvider) -> dict:
        status = self._status_map().get(name)
        if status is not None:
            return status
        ok = provider.is_available()   # a provider under a name we do not model
        return {"available": ok, "detail": "The provider reports that it is not ready."}

    @staticmethod
    def _unavailable_error(provider: ModelProvider, status: dict) -> ConflictError:
        return ConflictError(f"{provider.label} is unavailable: {status['detail']}")

    def set_model(self, name: str) -> None:
        name = name.lower().strip()
        with self._lock:
            if name not in self._providers or self.rag is None:
                available = ", ".join(self._providers) or "none"
                raise BadRequestError(f"Unknown model '{name}'. Available: {available}")
            provider = self._providers[name]
            status = self._status_for(name, provider)
            if not status["available"]:
                raise self._unavailable_error(provider, status)
            self._active_provider_name = name
            self.rag.provider = provider
        self._state_changed()

    # ── model status, refresh and API settings ────────────────────

    def _apply_api_settings(self, providers: Optional[dict[str, ModelProvider]] = None) -> None:
        """Push the effective key, endpoint and model into the API provider,
        so a save takes effect without a restart."""
        eff = self._settings.effective()
        for provider in (providers if providers is not None else self._providers).values():
            apply = getattr(provider, "apply", None)
            if callable(apply):
                apply(eff.api_key, eff.endpoint, eff.model)

    @staticmethod
    def _scrub(text: str, key: str) -> str:
        """Defence in depth: a tester must not echo the key, but if one does,
        it never leaves this function. Keys under 4 characters are skipped,
        because replacing them would garble ordinary text."""
        if len(key) < 4:
            return text
        return text.replace(key, "••••")

    def _run_api_test(self) -> None:
        """Run the connection test (network I/O, no lock held) and cache the
        result for the settings it ran with. With no key, clears the cache."""
        eff = self._settings.effective()
        if not eff.has_key:
            with self._cache_lock:
                self._api_cache = None
            return
        try:
            result = self._api_tester(eff.endpoint, eff.api_key)
            if not isinstance(result, ApiTestResult):
                raise TypeError("tester returned an unexpected result")
        except Exception as exc:
            logger.warning("API connection test failed (%s)", type(exc).__name__)
            result = ApiTestResult(
                "error", "Cannot reach server",
                "The connection test could not be completed. Check your "
                "internet connection and the endpoint in the API settings, "
                "then press Re-check.",
            )
        result = ApiTestResult(
            result.state,
            self._scrub(result.title, eff.api_key),
            self._scrub(result.detail, eff.api_key),
            result.tested,
        )
        cached = _CachedTest(eff.fingerprint, result, time.time())
        with self._cache_lock:
            # Settings changed while the test ran: the result describes a
            # setup that is gone, so drop it instead of replacing a newer one.
            if self._settings.effective().fingerprint == eff.fingerprint:
                self._api_cache = cached

    def _auto_switch(self) -> None:
        """If the active provider is unavailable and another one is usable,
        switch to the first usable one (order local, api) and say so."""
        notice: Optional[str] = None
        with self._lock:
            if self.rag is None or not self._providers:
                return
            statuses = self._status_map()
            old = self._active_provider_name
            if self._status_for(old, self._providers.get(old) or self.rag.provider)["available"]:
                return
            for name in PROVIDER_ORDER:
                if name == old or name not in self._providers:
                    continue
                if statuses[name]["available"]:
                    old_label = (self._providers.get(old) or self.rag.provider).label
                    new_provider = self._providers[name]
                    self._active_provider_name = name
                    self.rag.provider = new_provider
                    notice = (
                        f"Switched to {new_provider.label} because "
                        f"{old_label} is unavailable."
                    )
                    break
        if notice:
            self._system("info", notice)

    def refresh_model(self) -> None:
        """Re-check both providers (POST /api/model/refresh).

        The local check is a file stat. The API check is one HTTP request, made
        on the calling thread without holding ``_lock``. If providers were never
        created, try the factory again first.
        """
        with self._install_lock:   # not _lock: the factory may be slow
            if not self._providers:
                try:
                    self._install_providers(self._providers_factory())
                    self._set_provider_warning(None)
                except Exception as exc:
                    logger.exception("could not create model providers")
                    self._set_provider_warning(exc)
        self._run_api_test()
        self._auto_switch()
        self._state_changed()

    def save_api_settings(
        self,
        *,
        endpoint: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        clear_key: bool = False,
    ) -> None:
        """Validate, save to settings.json, apply to the running provider,
        invalidate the cached test, test again, auto-switch (PUT /api/model/api).

        Raises InvalidValueError (422) for bad values. Messages name the field
        and never contain the value.
        """
        if endpoint is None and model is None and api_key is None and not clear_key:
            raise InvalidValueError("Nothing to change")
        try:
            self._settings.update(
                endpoint=endpoint, model=model, api_key=api_key, clear_key=clear_key)
        except SettingsValueError as exc:
            raise InvalidValueError(str(exc)) from None
        except OSError as exc:
            logger.error("could not save settings (%s)", type(exc).__name__)
            raise ServiceError(
                "Could not save the API settings: "
                f"{exc.strerror or type(exc).__name__}. "
                "Check that the ReZone folder is writable."
            ) from None
        with self._cache_lock:
            self._api_cache = None
        self._apply_api_settings()
        self._run_api_test()
        self._auto_switch()
        self._state_changed()

    def _start_background_test(self) -> None:
        """One connection test after startup, when a key is set. Never blocks
        readiness and never raises."""
        if not self._settings.effective().has_key:
            return

        def run() -> None:
            try:
                if self._closing:
                    return
                self._run_api_test()
                if not self._closing:
                    self._state_changed()
            except Exception as exc:
                logger.warning("background API test failed (%s)", type(exc).__name__)

        threading.Thread(target=run, daemon=True, name="api-test").start()

    # ── questions ─────────────────────────────────────────────────

    def ask(self, text: str) -> str:
        """Run now if idle, else queue. Returns the question id."""
        with self._lock:
            if self._closing:
                raise ConflictError("Server is shutting down.")
            provider = self._providers.get(self._active_provider_name)
            if self.rag is None or provider is None:
                raise ConflictError(
                    "No model is available because the model providers could not "
                    "be created. Press Re-check in the model settings to try again."
                )
            status = self._status_for(self._active_provider_name, provider)
            if not status["available"]:
                raise self._unavailable_error(provider, status)
            ws_ids, name_map = self._get_scope_ids()
            if not ws_ids:
                raise ConflictError("No workspace. Create one first.")
            item = PendingItem(uuid.uuid4().hex, text, ws_ids)
            if self._processing is None:
                self._launch(item, name_map)
            else:
                self._pending.append(item)
        self._state_changed()
        return item.id

    def cancel(self) -> None:
        with self._lock:
            if self._processing is not None and self._cancel_event is not None:
                self._cancel_event.set()
        self._state_changed()

    def _launch(self, item: PendingItem, name_map: dict[str, str]) -> None:
        """Start the worker for ``item``. Caller holds the lock."""
        self._processing = item
        self._cancel_event = threading.Event()
        self._worker = threading.Thread(
            target=self._run_question,
            args=(self.rag, item, name_map, self._cancel_event),
            daemon=True,
            name="question-worker",
        )
        self._worker.start()

    def _run_question(self, rag: RAGPipeline, item: PendingItem,
                      name_map: dict[str, str],
                      cancel_event: threading.Event) -> None:
        try:
            answer = rag.ask(item.text, item.ws_ids, name_map, cancel_event=cancel_event)
        except RAGCancelled:
            event: Event = {"type": "answer_cancelled", "id": item.id}
        except Exception as exc:
            logger.exception("question failed")
            event = {
                "type": "answer_error",
                "id": item.id,
                "message": str(exc) or type(exc).__name__,
            }
        else:
            event = {
                "type": "answer",
                "id": item.id,
                "text": answer.text,
                "sources": [
                    {
                        "workspace": s.get("workspace", "?"),
                        "text": s.get("text", ""),
                        "t": s.get("t", 0),
                    }
                    for s in answer.sources
                ],
                "scopeNames": list(name_map.values()),
            }
        self._emit(event)
        with self._lock:
            self._processing = None
            self._worker = None
            self._cancel_event = None
            self._dequeue_next()
        self._state_changed()

    def _dequeue_next(self) -> None:
        """Launch the next pending item, skipping ones whose workspaces are gone.

        Caller holds the lock. Mirrors LectureAssistantApp._dequeue_next.
        """
        while self._pending and not self._closing:
            item = self._pending.pop(0)
            snapshot = dict(self.ws_manager.workspaces)
            ws_ids = [w for w in item.ws_ids if w in snapshot]
            if not ws_ids:
                self._system("info", "No valid workspace for queued question, skipped.")
                self._emit({
                    "type": "answer_error",
                    "id": item.id,
                    "message": "Skipped: the workspace for this question was deleted.",
                })
                continue
            name_map = {w: snapshot[w].name for w in ws_ids}
            self._launch(item._replace(ws_ids=ws_ids), name_map)
            return

    # ── indexing callback ─────────────────────────────────────────

    def _on_chunk_indexed(self, workspace_id: str, entry: dict) -> None:
        """IndexPipeline callback (index thread): record and push the entry."""
        ws = self.ws_manager.workspaces.get(workspace_id)
        if ws is None:
            return  # deleted between recording and indexing
        src = entry.get("source", "")
        ws.source = merge_source(ws.source, src)
        self.ws_manager.append_transcript(workspace_id, entry)

        job = self._ingest_job
        if job is not None and job.workspace_id == workspace_id \
                and src == f"file:{job.file}":
            job.chunks += 1
            job.last_activity = time.monotonic()

        self._emit({
            "type": "transcript",
            "workspaceId": workspace_id,
            "entry": _entry_dict(entry),
        })
        self._state_changed()

    # ── uploads ───────────────────────────────────────────────────

    def upload_file(self, ws_id: str, filename: Optional[str], fileobj: BinaryIO) -> str:
        """Save an upload under uploads/ and start ingestion. Returns the stored name."""
        self._require_workspace(ws_id)
        safe = sanitize_upload_name(filename, set(self.file_ingest.SUPPORTED_EXTENSIONS))

        with self._upload_lock:
            self._check_ingest()
            if self._ingest_job is not None or self.file_ingest.is_running:
                raise ConflictError("Ingestion already in progress. Wait for it to finish.")

            # One directory per upload keeps the name FileIngestion reports
            # (basename) equal to the sanitized name, with no collisions.
            directory = self._uploads_dir / uuid.uuid4().hex
            directory.mkdir(parents=True)
            dest = directory / safe
            try:
                with open(dest, "wb") as out:
                    shutil.copyfileobj(fileobj, out, 1024 * 1024)
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise

            job = _IngestJob(ws_id, safe, directory, last_activity=time.monotonic())
            self._ingest_job = job
            try:
                self.file_ingest.ingest(str(dest), ws_id)
            except RuntimeError:
                self._ingest_job = None
                shutil.rmtree(directory, ignore_errors=True)
                raise ConflictError("Ingestion already in progress. Wait for it to finish.") from None
            except BaseException:
                self._ingest_job = None
                shutil.rmtree(directory, ignore_errors=True)
                raise

            # FileIngestion sets its running flag inside the worker thread, a
            # moment after ingest() returns. Wait for it so the tick cannot
            # mistake "not started yet" for "already finished".
            deadline = time.monotonic() + 1.0
            while not self.file_ingest.is_running and time.monotonic() < deadline:
                time.sleep(0.01)
            job.starting = False

        self._state_changed()
        return safe

    def _check_ingest(self) -> None:
        """Detect the end of an ingestion and report it once.

        FileIngestion swallows errors and sets progress to 1.0 in all cases, so
        success is judged by whether any chunk of this file reached the index.
        """
        job = self._ingest_job
        if job is None or job.starting:
            return
        now = time.monotonic()
        if self.file_ingest.is_running:
            job.ended = False
            return
        if not job.ended:
            job.ended = True
            job.last_activity = now
        if not self.indexer.queue.empty():
            job.last_activity = now  # chunks still waiting to be embedded
            return
        settle = self.INGEST_SETTLE if job.chunks else self.INGEST_EMPTY_SETTLE
        if now - job.last_activity < settle:
            return

        with self._lock:
            if self._ingest_job is not job:
                return
            self._ingest_job = None
        shutil.rmtree(job.directory, ignore_errors=True)
        if job.chunks:
            self._system("info", f"Finished ingesting {job.file}.")
        else:
            self._system(
                "error",
                f"Ingestion of {job.file} produced no transcript. The file may be "
                "unreadable or contain no speech.",
            )
        self._state_changed()


# ── default wiring ────────────────────────────────────────────────────

def build_default_service() -> ReZoneService:
    """Service wired to the real pipelines. Imports the heavy modules lazily."""
    from assistant.config import ensure_directories, validate_environment

    ensure_directories()

    def indexer_factory(on_index):
        from assistant.indexer import IndexPipeline
        return IndexPipeline(on_index=on_index)

    def audio_factory(index_queue, get_active_ws_id):
        from assistant.audio import AudioPipeline
        return AudioPipeline(index_queue, get_active_ws_id)

    def file_ingest_factory(index_queue, get_active_ws_id):
        from assistant.file_ingest import FileIngestion
        return FileIngestion(index_queue, get_active_ws_id)

    def providers_factory() -> dict[str, ModelProvider]:
        return {"local": LocalGGUFProvider(), "api": RealKeyAgnesProvider()}

    return ReZoneService(
        indexer_factory=indexer_factory,
        audio_factory=audio_factory,
        file_ingest_factory=file_ingest_factory,
        providers_factory=providers_factory,
        warnings_provider=validate_environment,
        settings=SettingsStore(SETTINGS_FILE),
    )
