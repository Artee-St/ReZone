"""User-editable API settings, stored in ``settings.json`` in the project root.

The file holds three optional fields: ``apiKey``, ``endpoint`` and ``model``.
The API key is write-only: nothing in this module logs it, puts it in an error
message, or includes it in ``repr()``. Callers get a masked ``key_hint`` only.

Effective values (see ``SettingsStore.effective``):

- key: the saved key if it is a real one, else the ``AGNES_API_KEY``
  environment variable if that is real, else none.
- endpoint and model: the saved value, else the default from ``config.py``
  (which itself comes from the environment or a built-in).

A missing or damaged file is never fatal: it is logged and defaults are used.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from assistant.config import AGNES_API_ENDPOINT, AGNES_MODEL, ROOT

logger = logging.getLogger(__name__)

SETTINGS_FILE = ROOT / "settings.json"
PLACEHOLDER_API_KEY = "yourkey"
ENV_KEY_NAME = "AGNES_API_KEY"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

MAX_ENDPOINT_LEN = 2048
MAX_MODEL_LEN = 200
MAX_KEY_LEN = 512

KEY_SOURCES = ("settings", "env", "none")


def has_real_api_key(key: Optional[str]) -> bool:
    """True when an Agnes key is set and is not the "yourkey" placeholder."""
    key = (key or "").strip()
    return bool(key) and key != PLACEHOLDER_API_KEY


# ── validation ────────────────────────────────────────────────────────

class SettingsValueError(ValueError):
    """A submitted value is invalid. ``str(exc)`` is ``"<field>: <reason>"``.

    The message never contains the offending value (it may be the API key).
    """

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = field_name


def _has_space_or_control(text: str) -> bool:
    return any(
        ch.isspace() or unicodedata.category(ch).startswith("C") for ch in text
    )


def validate_endpoint(value: str) -> str:
    """Return the cleaned endpoint URL or raise SettingsValueError."""
    text = value.strip()
    if not text:
        raise SettingsValueError("endpoint", "must not be empty.")
    if len(text) > MAX_ENDPOINT_LEN:
        raise SettingsValueError(
            "endpoint", f"must be at most {MAX_ENDPOINT_LEN} characters.")
    if _has_space_or_control(text):
        raise SettingsValueError(
            "endpoint", "must not contain spaces or control characters.")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018  (raises ValueError for a bad port)
    except ValueError:
        raise SettingsValueError("endpoint", "is not a valid URL.") from None
    if parts.scheme not in ("http", "https"):
        raise SettingsValueError(
            "endpoint", "must start with https:// (http:// only for localhost).")
    if not host:
        raise SettingsValueError("endpoint", "must include a host name.")
    if "@" in parts.netloc:
        raise SettingsValueError(
            "endpoint", "must not contain a user name or password.")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise SettingsValueError(
            "endpoint",
            "must use https://. http:// is allowed only for localhost, "
            "127.0.0.1 and ::1.")
    return text


def validate_model(value: str) -> str:
    """Return the cleaned model name or raise SettingsValueError."""
    text = value.strip()
    if not text:
        raise SettingsValueError("model", "must not be empty.")
    if len(text) > MAX_MODEL_LEN:
        raise SettingsValueError(
            "model", f"must be at most {MAX_MODEL_LEN} characters.")
    if any(unicodedata.category(ch).startswith("C") for ch in text):
        raise SettingsValueError("model", "must not contain control characters.")
    return text


def validate_api_key(value: str) -> str:
    """Return the key unchanged or raise SettingsValueError.

    Printable ASCII only: a key travels in an HTTP header, and a non-ASCII
    character would fail there with an error text that quotes that character.
    """
    if not value:
        raise SettingsValueError("apiKey", "must not be empty.")
    if len(value) > MAX_KEY_LEN:
        raise SettingsValueError(
            "apiKey", f"must be at most {MAX_KEY_LEN} characters.")
    if not all(0x21 <= ord(ch) <= 0x7E for ch in value):
        raise SettingsValueError(
            "apiKey",
            "must not contain spaces, line breaks or non-ASCII characters.")
    return value


# ── effective values ──────────────────────────────────────────────────

@dataclass(frozen=True)
class EffectiveSettings:
    """Values the API provider should use right now."""

    endpoint: str
    model: str
    api_key: str = field(default="", repr=False)   # never in repr/logs
    key_source: str = "none"                       # settings | env | none

    @property
    def has_key(self) -> bool:
        return self.key_source != "none"

    @property
    def key_hint(self) -> str:
        """"" without a key, else "••••" plus the last 4 characters.

        Keys of 8 characters or fewer show only "••••".
        """
        if not self.has_key:
            return ""
        if len(self.api_key) <= 8:
            return "••••"
        return "••••" + self.api_key[-4:]

    @property
    def fingerprint(self) -> str:
        """Changes whenever key, endpoint or model changes. A digest, so the
        key itself is not kept in cached results."""
        raw = json.dumps([self.api_key, self.endpoint, self.model])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── store ─────────────────────────────────────────────────────────────

class SettingsStore:
    """Reads and writes settings.json. Thread-safe.

    ``path=None`` keeps everything in memory (nothing is read or written),
    which is what tests and ``ReZoneService`` without an explicit store use.
    ``env_key`` returns the environment key (default: ``AGNES_API_KEY``).
    """

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        env_key: Optional[Callable[[], Optional[str]]] = None,
        default_endpoint: Optional[str] = None,
        default_model: Optional[str] = None,
    ) -> None:
        self._path = Path(path) if path is not None else None
        self._env_key = env_key or (lambda: os.environ.get(ENV_KEY_NAME, ""))
        self._default_endpoint = (
            AGNES_API_ENDPOINT if default_endpoint is None else default_endpoint)
        self._default_model = (
            AGNES_MODEL if default_model is None else default_model)
        self._write_lock = threading.Lock()
        self._warned_env = False
        # Replaced as a whole on every change, so readers need no lock.
        self._data: dict[str, str] = {}
        self.load()

    @property
    def path(self) -> Optional[Path]:
        return self._path

    # reading

    def load(self) -> None:
        """(Re)read the file. Never raises."""
        self._data = self._read_file() if self._path is not None else {}

    def _read_file(self) -> dict[str, str]:
        path = self._path
        assert path is not None
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            # Class name only: a parse error text can quote file content.
            logger.warning(
                "Could not read %s (%s). Using default settings.",
                path, type(exc).__name__)
            return {}
        if not isinstance(raw, dict):
            logger.warning("%s does not hold a JSON object. Using default settings.", path)
            return {}

        data: dict[str, str] = {}
        checks: dict[str, Callable[[str], str]] = {
            "endpoint": validate_endpoint,
            "model": validate_model,
            "apiKey": lambda v: validate_api_key(v.strip()),
        }
        for name, check in checks.items():
            value = raw.get(name)
            if value is None or value == "":
                continue
            try:
                if not isinstance(value, str):
                    raise SettingsValueError(name, "must be a string.")
                data[name] = check(value)
            except SettingsValueError:
                logger.warning("Ignoring invalid %r value in %s.", name, path)
        return data

    def _env_key_value(self) -> str:
        raw = (self._env_key() or "").strip()
        if not has_real_api_key(raw):
            return ""
        try:
            return validate_api_key(raw)
        except SettingsValueError:
            if not self._warned_env:
                self._warned_env = True
                logger.warning(
                    "%s is ignored: it contains characters that are not "
                    "allowed in an API key.", ENV_KEY_NAME)
            return ""

    def effective(self) -> EffectiveSettings:
        data = self._data
        saved = data.get("apiKey", "")
        if has_real_api_key(saved):
            key, source = saved, "settings"
        else:
            env = self._env_key_value()
            key, source = (env, "env") if env else ("", "none")
        return EffectiveSettings(
            endpoint=data.get("endpoint") or self._default_endpoint,
            model=data.get("model") or self._default_model,
            api_key=key,
            key_source=source,
        )

    # writing

    def update(
        self,
        *,
        endpoint: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        clear_key: bool = False,
    ) -> None:
        """Validate every given field, then save them together.

        Raises SettingsValueError for a bad value (nothing is written) and
        OSError if the file cannot be written (memory stays unchanged).
        """
        if clear_key and api_key is not None:
            raise SettingsValueError(
                "clearKey", "cannot be combined with apiKey.")
        changes: dict[str, str] = {}
        if endpoint is not None:
            changes["endpoint"] = validate_endpoint(endpoint)
        if model is not None:
            changes["model"] = validate_model(model)
        if api_key is not None:
            changes["apiKey"] = validate_api_key(api_key)

        with self._write_lock:
            data = dict(self._data)
            data.update(changes)
            if clear_key:
                data.pop("apiKey", None)
            if self._path is not None:
                self._write_file(data)
            self._data = data

    def _write_file(self, data: dict[str, Any]) -> None:
        """Atomic write: temp file in the same folder, then os.replace."""
        path = self._path
        assert path is not None
        tmp = path.with_name(path.name + ".tmp")
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        try:
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0),
                0o600,
            )
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        try:  # owner-only where the platform supports it
            os.chmod(path, 0o600)
        except OSError:
            pass
