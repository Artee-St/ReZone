"""Tests for model status, API settings and the connection test.

No real network and no real settings.json: the connection test is replaced by
a fake (or runs against a fake opener), and every SettingsStore points into
tmp_path. Fakes and helpers come from tests/test_server.py.
"""
from __future__ import annotations

import email.message
import io
import json
import logging
import os
import queue
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request as urlrequest

import pytest
from fastapi.testclient import TestClient

from assistant.model_provider import AgnesAPIProvider
from assistant.service import (
    API_TEST_TIMEOUT, ApiTestResult, RealKeyAgnesProvider, _NoRedirect,
    _RedirectBlocked, check_api_connection, models_url,
)
from assistant.settings import (
    SettingsStore, SettingsValueError, validate_api_key, validate_endpoint,
)
from test_server import (
    BASE, WS_URL, FakeApiProvider, FakeProvider, make_env, new_ws, next_event,
    wait_for, ws_recv,
)

KEY = "sk-TOPSECRET-0123456789abcdef"
KEY_HINT = "••••cdef"
ENDPOINT = "https://api.example.test/v1/chat/completions"
READY = ApiTestResult("ready", "Connected", "Connected to api.example.test.")


# ── helpers ───────────────────────────────────────────────────────────

@pytest.fixture
def menv(tmp_path):
    e = make_env(tmp_path)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready, what="service start")
        e.indexer = e.indexers[0]
        yield e


def put_api(e, **body):
    return e.client.put("/api/model/api", json=body)


def model_of(e) -> dict:
    return e.client.get("/api/state").json()["model"]


def api_status(e) -> dict:
    return next(p for p in model_of(e)["providers"] if p["name"] == "api")


def local_status(e) -> dict:
    return next(p for p in model_of(e)["providers"] if p["name"] == "local")


def drain(q: "queue.Queue") -> list[dict]:
    out = []
    while True:
        try:
            out.append(q.get_nowait())
        except queue.Empty:
            return out


def system_texts(q) -> list[str]:
    return [ev["text"] for ev in drain(q) if ev["type"] == "system"]


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getcode(self):
        return self.status


class FakeOpener:
    """Stands in for a urllib opener. ``outcome`` is a status code or an
    exception (or a callable that builds one)."""

    def __init__(self, outcome):
        self.outcome = outcome
        self.requests: list = []
        self.timeouts: list = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        self.timeouts.append(timeout)
        out = self.outcome() if callable(self.outcome) else self.outcome
        if isinstance(out, BaseException):
            raise out
        if out == 200:
            return FakeResponse(200)
        raise urllib.error.HTTPError(req.full_url, out, "msg", {}, io.BytesIO(b""))


# ── settings.py ───────────────────────────────────────────────────────

def store(tmp_path, env_key="", **kw) -> SettingsStore:
    return SettingsStore(tmp_path / "settings.json", env_key=lambda: env_key, **kw)


def test_missing_file_uses_defaults(tmp_path):
    s = store(tmp_path, default_endpoint=ENDPOINT, default_model="m-default")
    eff = s.effective()
    assert (eff.endpoint, eff.model) == (ENDPOINT, "m-default")
    assert (eff.has_key, eff.key_source, eff.key_hint) == (False, "none", "")
    assert not (tmp_path / "settings.json").exists()   # reading never creates it


@pytest.mark.parametrize("content", [
    b'{"apiKey": "sk-LEAKYLEAKYLEAKY", "endpoi',          # truncated JSON
    b"\xff\xfe not utf-8 \x00\x01",                        # undecodable
    b'["sk-LEAKYLEAKYLEAKY"]',                             # wrong top-level type
    b'{"apiKey": 5, "endpoint": ["x"], "model": {"a": 1}}',  # wrong value types
    b'{"endpoint": "http://example.com/x", "model": "", "apiKey": "has space"}',
    b"",
])
def test_corrupt_settings_file_falls_back_to_defaults(tmp_path, caplog, content):
    caplog.set_level(logging.DEBUG)
    path = tmp_path / "settings.json"
    path.write_bytes(content)
    s = SettingsStore(path, env_key=lambda: "", default_endpoint=ENDPOINT,
                      default_model="m-default")
    eff = s.effective()
    assert (eff.endpoint, eff.model, eff.key_source) == (ENDPOINT, "m-default", "none")
    assert "LEAKY" not in caplog.text
    # and a save over a damaged file works
    s.update(model="fresh")
    assert json.loads(path.read_text(encoding="utf-8")) == {"model": "fresh"}


def test_partly_valid_file_keeps_the_valid_fields(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"endpoint": "http://example.com/x", "model": "good-model"}),
        encoding="utf-8")
    eff = store(tmp_path, default_endpoint=ENDPOINT).effective()
    assert eff.model == "good-model" and eff.endpoint == ENDPOINT


def test_save_roundtrip_utf8_and_no_temp_file_left(tmp_path):
    s = store(tmp_path)
    s.update(endpoint=ENDPOINT, model="模型-1", api_key=KEY)
    path = tmp_path / "settings.json"
    data = json.loads(path.read_bytes().decode("utf-8"))
    assert data == {"endpoint": ENDPOINT, "model": "模型-1", "apiKey": KEY}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]
    again = store(tmp_path).effective()
    assert (again.endpoint, again.model, again.api_key) == (ENDPOINT, "模型-1", KEY)
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0


def test_failed_replace_keeps_old_file_and_memory_and_removes_temp(tmp_path, monkeypatch):
    s = store(tmp_path)
    s.update(model="old-model", api_key=KEY)
    path = tmp_path / "settings.json"
    before = path.read_bytes()

    def boom(*a, **k):
        raise OSError(13, "Permission denied")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", boom)
        with pytest.raises(OSError):
            s.update(model="new-model")
    assert path.read_bytes() == before
    assert not (tmp_path / "settings.json.tmp").exists()
    assert s.effective().model == "old-model"


def test_chmod_failure_is_ignored(tmp_path, monkeypatch):
    s = store(tmp_path)
    with monkeypatch.context() as m:
        def nope(*a, **k):
            raise OSError("chmod not supported")
        m.setattr(os, "chmod", nope)
        s.update(model="m")
    assert s.effective().model == "m"


def test_key_priority_and_source(tmp_path):
    s = store(tmp_path, env_key="sk-from-the-environment")
    assert (s.effective().key_source, s.effective().api_key) == ("env", "sk-from-the-environment")
    s.update(api_key=KEY)
    assert (s.effective().key_source, s.effective().api_key) == ("settings", KEY)
    s.update(clear_key=True)
    assert s.effective().key_source == "env"
    assert "apiKey" not in json.loads((tmp_path / "settings.json").read_text("utf-8"))


@pytest.mark.parametrize("env_key", ["", "yourkey", "  yourkey ", "   "])
def test_placeholder_or_empty_env_key_is_no_key(tmp_path, env_key):
    eff = store(tmp_path, env_key=env_key).effective()
    assert (eff.has_key, eff.key_source, eff.api_key) == (False, "none", "")


def test_saved_placeholder_key_is_not_real_and_falls_back_to_env(tmp_path):
    s = store(tmp_path, env_key="sk-from-the-environment")
    s.update(api_key="yourkey")
    assert s.effective().key_source == "env"


@pytest.mark.parametrize("key, hint", [
    (KEY, KEY_HINT),
    ("abcdefghij", "••••ghij"),
    ("123456789", "••••6789"),
    ("12345678", "••••"),
    ("abc", "••••"),
])
def test_key_hint(tmp_path, key, hint):
    s = store(tmp_path)
    s.update(api_key=key)
    assert s.effective().key_hint == hint
    assert key not in repr(s.effective())      # dataclass repr hides the key


def test_fingerprint_changes_with_key_endpoint_and_model(tmp_path):
    s = store(tmp_path)
    s.update(api_key=KEY)
    seen = {s.effective().fingerprint}
    s.update(model="other")
    seen.add(s.effective().fingerprint)
    s.update(endpoint="https://other.example.test/v1/chat/completions")
    seen.add(s.effective().fingerprint)
    s.update(api_key=KEY + "x")
    seen.add(s.effective().fingerprint)
    assert len(seen) == 4
    assert KEY not in "".join(seen)


def test_clear_key_with_api_key_is_rejected(tmp_path):
    with pytest.raises(SettingsValueError) as exc:
        store(tmp_path).update(api_key=KEY, clear_key=True)
    assert KEY not in str(exc.value)


@pytest.mark.parametrize("url", [
    "https://api.example.test/v1/chat/completions",
    "http://localhost:8080/v1/chat/completions",
    "http://127.0.0.1/v1/chat/completions",
    "http://[::1]:11434/v1/chat/completions",
    "HTTP://LocalHost/x",
])
def test_valid_endpoints(url):
    assert validate_endpoint(url) == url


@pytest.mark.parametrize("url", [
    "", "   ", "http://example.com/x", "http://10.0.0.5/x", "ftp://example.com/x",
    "https://", "https:///path", "example.com/v1", "/v1/chat/completions",
    "https://exa mple.com/x", "https://example.com/\nx", "https://u:p@example.com/x",
    "https://example.com:99999/x", "http://[::1/x", "x" * 3000,
])
def test_invalid_endpoints(url):
    with pytest.raises(SettingsValueError) as exc:
        validate_endpoint(url)
    assert str(exc.value).startswith("endpoint:")


@pytest.mark.parametrize("key", [
    "", "has space", "tab\tkey", "new\nline", "nul\x00key", "k" * 513, "ключ-ключ", "key​zero",
])
def test_invalid_api_keys_name_the_field_not_the_value(key):
    with pytest.raises(SettingsValueError) as exc:
        validate_api_key(key)
    assert str(exc.value).startswith("apiKey:")
    if len(key) > 3:
        assert key not in str(exc.value)


def test_api_key_length_limits():
    assert validate_api_key("k") == "k"
    assert validate_api_key("k" * 512) == "k" * 512


# ── connection test: mapping, headers, redirects ──────────────────────

def test_models_url_derivation():
    assert models_url(ENDPOINT) == "https://api.example.test/v1/models"
    assert models_url("http://localhost:8080/chat/completions") == "http://localhost:8080/models"
    for other in ("https://api.example.test/v1/completions",
                  "https://api.example.test/v1/chat/completions/",
                  "https://api.example.test/v1/chat/completions?x=1",
                  "https://api.example.test/v1", "not a url/chat/completions", ""):
        assert models_url(other) is None


OUTCOMES = [
    pytest.param(200, "ready", True, "Connected", id="200"),
    pytest.param(401, "error", False, "Key rejected", id="401"),
    pytest.param(403, "error", False, "Key rejected", id="403"),
    pytest.param(500, "error", False, "Server error", id="500"),
    pytest.param(502, "error", False, "Server error", id="502"),
    pytest.param(503, "error", False, "Server error", id="503"),
    pytest.param(404, "unverified", True, "Key saved, could not test", id="404"),
    pytest.param(405, "unverified", True, "Key saved, could not test", id="405"),
    pytest.param(lambda: urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")),
                 "error", False, "Cannot reach server", id="dns"),
    pytest.param(lambda: urllib.error.URLError(ConnectionRefusedError(10061, "refused")),
                 "error", False, "Cannot reach server", id="connect"),
    pytest.param(lambda: urllib.error.URLError(ssl.SSLError("handshake failed")),
                 "error", False, "Cannot reach server", id="tls"),
    pytest.param(lambda: urllib.error.URLError(ssl.SSLCertVerificationError("bad cert")),
                 "error", False, "Cannot reach server", id="tls-cert"),
    pytest.param(lambda: socket.timeout("timed out"),
                 "error", False, "Cannot reach server", id="timeout-read"),
    pytest.param(lambda: urllib.error.URLError(socket.timeout("timed out")),
                 "error", False, "Cannot reach server", id="timeout-connect"),
    pytest.param(lambda: _RedirectBlocked(302),
                 "error", False, "Cannot reach server", id="redirect"),
    pytest.param(301, "error", False, "Cannot reach server", id="redirect-http-error"),
    pytest.param(lambda: RuntimeError(f"weird failure {KEY}"),
                 "error", False, "Cannot reach server", id="unexpected"),
]


@pytest.mark.parametrize("outcome, state, available, title", OUTCOMES)
def test_check_api_connection_maps_every_outcome(outcome, state, available, title):
    opener = FakeOpener(outcome)
    res = check_api_connection(ENDPOINT, KEY, opener=opener)
    assert (res.state, res.title) == (state, title)
    assert res.tested is True
    assert KEY not in res.title and KEY not in res.detail
    assert res.detail.endswith(".") and len(res.detail) > 20     # a sentence, not a code
    assert "api.example.test" in res.detail


def test_request_is_get_models_with_bearer_header_and_six_second_timeout():
    opener = FakeOpener(200)
    check_api_connection(ENDPOINT, KEY, opener=opener)
    (req,) = opener.requests
    assert req.get_method() == "GET"
    assert req.full_url == "https://api.example.test/v1/models"
    assert req.get_header("Authorization") == f"Bearer {KEY}"
    assert req.data is None
    assert opener.timeouts == [API_TEST_TIMEOUT] == [6.0]


@pytest.mark.parametrize("endpoint", [
    "https://api.example.test/v1/completions",
    "https://api.example.test/v1",
    "https://api.example.test/v1/chat/completions?x=1",
])
def test_unknown_endpoint_shape_is_inconclusive_and_sends_nothing(endpoint):
    opener = FakeOpener(200)
    res = check_api_connection(endpoint, KEY, opener=opener)
    assert (res.state, res.title, res.tested) == (
        "unverified", "Key saved, could not test", False)
    assert opener.requests == []


def test_slow_server_hits_the_wall_clock_deadline():
    class Slow:
        def open(self, req, timeout=None):
            time.sleep(1.0)
            return FakeResponse(200)

    t0 = time.monotonic()
    res = check_api_connection(ENDPOINT, KEY, opener=Slow(), deadline=0.05)
    assert time.monotonic() - t0 < 0.8
    assert (res.state, res.title) == ("error", "Cannot reach server")


def test_redirects_are_never_followed_and_the_key_is_sent_once():
    """Real _NoRedirect handler in a real opener chain, fake transport."""
    sent: list = []

    class Resp:
        code, msg = 302, "Found"

        def __init__(self):
            self.headers = email.message.Message()
            self.headers["Location"] = "https://evil.example.test/steal"

        def info(self):
            return self.headers

        def read(self, *a):
            return b""

        def close(self):
            pass

    class Transport(urlrequest.BaseHandler):
        handler_order = 500

        def https_open(self, req):
            sent.append((req.full_url, req.get_header("Authorization")))
            return Resp()

    opener = urlrequest.OpenerDirector()
    for h in (_NoRedirect(), urlrequest.HTTPErrorProcessor(), Transport()):
        opener.add_handler(h)

    res = check_api_connection(ENDPOINT, KEY, opener=opener)
    assert (res.state, res.title) == ("error", "Cannot reach server")
    assert sent == [("https://api.example.test/v1/models", f"Bearer {KEY}")]
    assert "evil.example.test" not in res.detail and KEY not in res.detail


# ── provider status via the API (every row of the table) ──────────────

def test_local_status_rows(tmp_path):
    e = make_env(tmp_path, model_file=False)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        st = local_status(e)
        assert (st["state"], st["available"], st["title"], st["checkedAt"]) == (
            "missing", False, "Model file not found", None)
        assert st["detail"] == (
            f"No GGUF file at {e.model_path}. Put one there, then press Re-check.")
        e.model_path.write_bytes(b"gguf")
        st = local_status(e)
        assert (st["state"], st["available"], st["title"]) == ("ready", True, "Ready")
        assert str(e.model_path) in st["detail"]


def test_api_status_no_key_rows(tmp_path):
    for env_key in ("", "yourkey"):
        e = make_env(tmp_path, env_key=env_key)
        with TestClient(e.app, base_url=BASE) as client:
            e.client = client
            wait_for(lambda: e.service.ready)
            st = api_status(e)
            assert (st["state"], st["available"], st["title"], st["checkedAt"]) == (
                "unconfigured", False, "No API key", None)
            assert "API key" in st["detail"]
            assert model_of(e)["apiConfig"]["hasKey"] is False


def test_api_status_key_set_but_never_tested(menv):
    menv.settings.update(api_key=KEY)          # saved outside the service: no test ran
    st = api_status(menv)
    assert (st["state"], st["available"], st["title"], st["checkedAt"]) == (
        "unverified", True, "Key saved, not tested", None)
    assert "Re-check" in st["detail"]
    assert menv.tester.calls == []


@pytest.mark.parametrize("outcome, state, available, title", OUTCOMES)
def test_api_status_after_test_for_every_outcome(menv, outcome, state, available, title):
    opener = FakeOpener(outcome)
    menv.service._api_tester = lambda ep, key: check_api_connection(ep, key, opener=opener)
    before = time.time()
    r = put_api(menv, apiKey=KEY)
    assert r.status_code == 200
    model = r.json()["model"]
    st = next(p for p in model["providers"] if p["name"] == "api")
    assert (st["state"], st["available"], st["title"]) == (state, available, title)
    assert before - 1 <= st["checkedAt"] <= time.time() + 1
    assert ("api" in model["available"]) is available
    assert KEY not in json.dumps(model)
    assert len(opener.requests) == 1


def test_api_status_inconclusive_endpoint_has_no_checked_at(menv):
    opener = FakeOpener(200)
    menv.service._api_tester = lambda ep, key: check_api_connection(ep, key, opener=opener)
    r = put_api(menv, apiKey=KEY, endpoint="https://api.example.test/v1/other")
    st = next(p for p in r.json()["model"]["providers"] if p["name"] == "api")
    assert (st["state"], st["available"], st["title"], st["checkedAt"]) == (
        "unverified", True, "Key saved, could not test", None)
    assert opener.requests == []


def test_providers_are_listed_local_then_api_and_label_is_the_active_one(menv):
    model = model_of(menv)
    assert [p["name"] for p in model["providers"]] == ["local", "api"]
    assert model["label"] == "local (fake)"
    menv.settings.update(api_key=KEY)
    menv.client.put("/api/model", json={"name": "api"})
    model = model_of(menv)
    assert (model["active"], model["label"]) == ("api", "api (fake)")
    assert [p["name"] for p in model["providers"]] == ["local", "api"]


def test_get_state_never_does_network_io(menv):
    menv.settings.update(api_key=KEY)
    menv.tester.raises = AssertionError("network used by get_state")
    for _ in range(5):
        assert menv.client.get("/api/state").status_code == 200
    with menv.client.websocket_connect(WS_URL) as ws:
        assert ws_recv(ws)["type"] == "state"
    assert menv.tester.calls == []


# ── PUT /api/model/api ────────────────────────────────────────────────

def test_save_key_returns_state_applies_and_persists(menv):
    r = put_api(menv, apiKey=KEY)
    assert r.status_code == 200
    model = r.json()["model"]
    cfg = model["apiConfig"]
    assert cfg["hasKey"] is True and cfg["keyHint"] == KEY_HINT and cfg["keySource"] == "settings"
    assert cfg["endpoint"] == menv.settings.effective().endpoint
    assert KEY not in r.text
    assert next(p for p in model["providers"] if p["name"] == "api")["state"] == "ready"
    assert menv.tester.calls == [(cfg["endpoint"], KEY)]
    assert menv.api.applied[-1] == (KEY, cfg["endpoint"], cfg["model"])
    saved = json.loads(menv.settings_path.read_text(encoding="utf-8"))
    assert saved == {"apiKey": KEY}


def test_omitted_fields_stay_and_all_fields_apply_together(menv):
    put_api(menv, apiKey=KEY)
    r = put_api(menv, model="my-model")
    cfg = r.json()["model"]["apiConfig"]
    assert cfg["model"] == "my-model" and cfg["hasKey"] and cfg["keyHint"] == KEY_HINT
    r = put_api(menv, endpoint="http://localhost:8080/v1/chat/completions", model="m2")
    cfg = r.json()["model"]["apiConfig"]
    assert cfg["endpoint"] == "http://localhost:8080/v1/chat/completions" and cfg["model"] == "m2"
    assert menv.api.applied[-1] == (KEY, cfg["endpoint"], "m2")
    assert json.loads(menv.settings_path.read_text("utf-8")) == {
        "apiKey": KEY, "endpoint": cfg["endpoint"], "model": "m2"}


@pytest.mark.parametrize("endpoint", [
    "https://api.example.test/v1/chat/completions",
    "http://localhost:8080/v1/chat/completions",
    "http://127.0.0.1:11434/v1/chat/completions",
    "http://[::1]:8000/v1/chat/completions",
])
def test_valid_endpoints_are_accepted(menv, endpoint):
    r = put_api(menv, endpoint=endpoint)
    assert r.status_code == 200
    assert r.json()["model"]["apiConfig"]["endpoint"] == endpoint


def test_limit_values_are_accepted(menv):
    assert put_api(menv, model="m" * 200).status_code == 200
    assert put_api(menv, apiKey="k" * 512).status_code == 200


def test_saving_the_placeholder_does_not_count_as_a_key(menv):
    r = put_api(menv, apiKey="yourkey")
    assert r.status_code == 200
    cfg = r.json()["model"]["apiConfig"]
    assert (cfg["hasKey"], cfg["keySource"], cfg["keyHint"]) == (False, "none", "")
    assert menv.tester.calls == []


@pytest.mark.parametrize("body, field", [
    ({"endpoint": "http://example.com/v1/chat/completions"}, "endpoint"),
    ({"endpoint": "ftp://example.com/x"}, "endpoint"),
    ({"endpoint": "https://"}, "endpoint"),
    ({"endpoint": ""}, "endpoint"),
    ({"endpoint": "https://exa mple.com/x"}, "endpoint"),
    ({"endpoint": "x" * 3000}, "endpoint"),
    ({"endpoint": 5}, "endpoint"),
    ({"model": ""}, "model"),
    ({"model": "   "}, "model"),
    ({"model": "m" * 201}, "model"),
    ({"model": "a\nb"}, "model"),
    ({"model": ["x"]}, "model"),
    ({"apiKey": ""}, "apiKey"),
    ({"apiKey": "has space " + KEY}, "apiKey"),
    ({"apiKey": KEY + "\n"}, "apiKey"),
    ({"apiKey": KEY + "\t" + KEY}, "apiKey"),
    ({"apiKey": KEY + "\x00"}, "apiKey"),
    ({"apiKey": KEY + "é"}, "apiKey"),
    ({"apiKey": KEY * 30}, "apiKey"),
    ({"apiKey": 123456789}, "apiKey"),
    ({"apiKey": {"k": KEY}}, "apiKey"),
    ({"apiKey": [KEY]}, "apiKey"),
    ({"clearKey": "maybe"}, "clearKey"),
    ({"apiKey": KEY, "clearKey": True}, "clearKey"),
    ({"endpoint": "https://good.example.test/v1/chat/completions", "apiKey": KEY + " x"}, "apiKey"),
    ({"model": "fine", "endpoint": "http://example.com/x", "apiKey": KEY}, "endpoint"),
])
def test_validation_errors_are_422_name_the_field_and_change_nothing(menv, body, field):
    before = model_of(menv)
    r = put_api(menv, **body)
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and field in detail
    assert KEY not in r.text
    assert model_of(menv) == before
    assert menv.tester.calls == []
    assert not menv.settings_path.exists()
    assert menv.api.applied == [] or all(a[0] == "" for a in menv.api.applied)


@pytest.mark.parametrize("raw", [
    f'{{"apiKey": "{KEY}"',                 # truncated JSON
    f'{{"apiKey": "{KEY}",}}',
    f'["{KEY}"]',
    f'"{KEY}"',
    f'{{"apiKey": "{KEY}", "endpoint": {{"x": "{KEY}"}}}}',
])
def test_malformed_bodies_never_echo_the_key(menv, raw):
    r = menv.client.put("/api/model/api", content=raw,
                        headers={"Content-Type": "application/json"})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)
    assert KEY not in r.text
    assert not menv.settings_path.exists()


@pytest.mark.parametrize("body", [{}, {"clearKey": False}, {"endpoint": None, "model": None}])
def test_nothing_to_change_is_422(menv, body):
    r = put_api(menv, **body)
    assert r.status_code == 422
    assert r.json() == {"detail": "Nothing to change"}
    assert menv.tester.calls == [] and not menv.settings_path.exists()


def test_clear_key_removes_saved_key_and_env_key_applies_again(tmp_path):
    e = make_env(tmp_path, env_key="sk-environment-key-9999")
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        assert model_of(e)["apiConfig"]["keySource"] == "env"
        cfg = put_api(e, apiKey=KEY).json()["model"]["apiConfig"]
        assert (cfg["keySource"], cfg["keyHint"]) == ("settings", KEY_HINT)
        assert e.api.applied[-1][0] == KEY
        cfg = put_api(e, clearKey=True).json()["model"]["apiConfig"]
        assert (cfg["keySource"], cfg["hasKey"], cfg["keyHint"]) == ("env", True, "••••9999")
        assert e.api.applied[-1][0] == "sk-environment-key-9999"
        assert "apiKey" not in json.loads(e.settings_path.read_text("utf-8"))


def test_clear_key_without_env_key_leaves_no_key(menv):
    put_api(menv, apiKey=KEY)
    r = put_api(menv, clearKey=True)
    assert r.status_code == 200
    model = r.json()["model"]
    assert model["apiConfig"] == {
        "endpoint": menv.settings.effective().endpoint,
        "model": menv.settings.effective().model,
        "hasKey": False, "keyHint": "", "keySource": "none",
    }
    st = next(p for p in model["providers"] if p["name"] == "api")
    assert (st["state"], st["available"], st["checkedAt"]) == ("unconfigured", False, None)
    assert menv.api.applied[-1][0] == ""
    assert len(menv.tester.calls) == 1            # only the test after the first save


def test_unwritable_settings_file_is_a_clear_500_and_changes_nothing(menv, monkeypatch):
    def boom(*a, **k):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(os, "replace", boom)
    r = put_api(menv, apiKey=KEY)
    monkeypatch.undo()
    assert r.status_code == 500
    assert "Could not save" in r.json()["detail"] and KEY not in r.text
    assert model_of(menv)["apiConfig"]["hasKey"] is False
    assert menv.tester.calls == []


def test_foreign_origin_cannot_save_settings(menv):
    r = menv.client.put("/api/model/api", json={"apiKey": KEY},
                        headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = menv.client.post("/api/model/refresh", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert not menv.settings_path.exists() and menv.tester.calls == []


def test_model_endpoints_are_503_while_starting(tmp_path):
    gate = threading.Event()
    e = make_env(tmp_path, start_gate=gate)
    try:
        with TestClient(e.app, base_url=BASE) as client:
            try:
                assert client.post("/api/model/refresh").status_code == 503
                assert client.put("/api/model/api", json={"model": "x"}).status_code == 503
            finally:
                gate.set()
            wait_for(lambda: e.service.ready)
    finally:
        gate.set()
    assert not e.settings_path.exists()


# ── cache invalidation ────────────────────────────────────────────────

@pytest.mark.parametrize("change", [
    {"model": "another-model"},
    {"endpoint": "https://other.example.test/v1/chat/completions"},
    {"api_key": KEY + "-rotated"},
])
def test_cached_test_is_dropped_when_key_endpoint_or_model_changes(menv, change):
    put_api(menv, apiKey=KEY)
    assert api_status(menv)["state"] == "ready"
    menv.settings.update(**change)             # changed behind the service's back
    st = api_status(menv)
    assert (st["state"], st["title"], st["checkedAt"]) == ("unverified", "Key saved, not tested", None)


def test_save_replaces_a_successful_result_with_the_new_failure(menv):
    put_api(menv, apiKey=KEY)
    assert api_status(menv)["state"] == "ready"
    menv.tester.result = ApiTestResult("error", "Key rejected", "The server rejected the key.")
    r = put_api(menv, model="changed")
    st = next(p for p in r.json()["model"]["providers"] if p["name"] == "api")
    assert (st["state"], st["title"], st["available"]) == ("error", "Key rejected", False)
    assert len(menv.tester.calls) == 2


def test_result_of_a_test_that_overlapped_a_settings_change_is_discarded(menv):
    def tester(endpoint, key):
        menv.settings.update(model="changed-while-testing")
        return READY

    menv.service._api_tester = tester
    put_api(menv, apiKey=KEY)
    st = api_status(menv)
    assert st["state"] == "unverified" and st["title"] == "Key saved, not tested"


# ── refresh ───────────────────────────────────────────────────────────

def test_refresh_tests_api_only_when_a_key_is_set(menv):
    r = menv.client.post("/api/model/refresh")
    assert r.status_code == 200 and menv.tester.calls == []
    menv.settings.update(api_key=KEY)
    r = menv.client.post("/api/model/refresh")
    assert menv.tester.calls == [(menv.settings.effective().endpoint, KEY)]
    st = next(p for p in r.json()["model"]["providers"] if p["name"] == "api")
    assert st["state"] == "ready"
    menv.client.post("/api/model/refresh")
    assert len(menv.tester.calls) == 2


def test_refresh_sends_a_state_change(menv):
    drain(menv.events)
    menv.client.post("/api/model/refresh")
    assert {"type": "state_changed"} in drain(menv.events)


def test_local_file_appearing_between_two_refreshes(tmp_path):
    e = make_env(tmp_path, model_file=False)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        assert model_of(e)["available"] == []
        r = client.post("/api/model/refresh")
        st = next(p for p in r.json()["model"]["providers"] if p["name"] == "local")
        assert st["state"] == "missing" and r.json()["model"]["available"] == []
        new_ws(e)
        assert client.post("/api/questions", json={"text": "q"}).status_code == 409

        e.model_path.write_bytes(b"gguf")            # the user drops a model in
        r = client.post("/api/model/refresh")
        st = next(p for p in r.json()["model"]["providers"] if p["name"] == "local")
        assert st["state"] == "ready" and r.json()["model"]["available"] == ["local"]
        assert client.post("/api/questions", json={"text": "q"}).status_code == 200
        next_event(e.events, "answer")

        e.model_path.unlink()                         # and removes it again
        r = client.post("/api/model/refresh")
        assert r.json()["model"]["available"] == []
        assert r.json()["model"]["active"] == "local"     # nothing to switch to


def test_local_file_shows_on_plain_state_without_refresh(tmp_path):
    e = make_env(tmp_path, model_file=False)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        assert local_status(e)["state"] == "missing"
        e.model_path.write_bytes(b"gguf")
        assert local_status(e)["state"] == "ready"


def test_auto_switch_follows_the_contract(menv):
    drain(menv.events)
    # key saved while local is active and available: no switch
    put_api(menv, apiKey=KEY)
    assert model_of(menv)["active"] == "local"
    assert system_texts(menv.events) == []

    menv.client.put("/api/model", json={"name": "api"})
    assert model_of(menv)["active"] == "api"

    # api becomes unavailable, local is fine: switch with a notice
    menv.tester.result = ApiTestResult("error", "Key rejected", "The server rejected the key.")
    r = menv.client.post("/api/model/refresh")
    assert r.json()["model"]["active"] == "local"
    assert r.json()["model"]["label"] == "local (fake)"
    assert system_texts(menv.events) == [
        "Switched to local (fake) because api (fake) is unavailable."]

    # api recovers: the service does not switch back while local is available
    menv.tester.result = READY
    r = menv.client.post("/api/model/refresh")
    assert r.json()["model"]["active"] == "local"
    assert system_texts(menv.events) == []


def test_auto_switch_on_clearing_the_key(menv):
    put_api(menv, apiKey=KEY)
    menv.client.put("/api/model", json={"name": "api"})
    drain(menv.events)
    r = put_api(menv, clearKey=True)
    assert r.json()["model"]["active"] == "local"
    assert system_texts(menv.events) == [
        "Switched to local (fake) because api (fake) is unavailable."]


def test_auto_switch_to_api_when_local_file_disappears(menv):
    put_api(menv, apiKey=KEY)
    assert model_of(menv)["active"] == "local"
    menv.model_path.unlink()
    drain(menv.events)
    r = menv.client.post("/api/model/refresh")
    assert r.json()["model"]["active"] == "api"
    assert system_texts(menv.events) == [
        "Switched to api (fake) because local (fake) is unavailable."]


def test_no_switch_when_nothing_else_is_usable(menv):
    put_api(menv, apiKey=KEY)
    menv.client.put("/api/model", json={"name": "api"})
    menv.model_path.unlink()
    menv.tester.result = ApiTestResult("error", "Key rejected", "The server rejected the key.")
    drain(menv.events)
    r = menv.client.post("/api/model/refresh")
    assert r.json()["model"]["active"] == "api" and r.json()["model"]["available"] == []
    assert system_texts(menv.events) == []


def test_active_provider_in_error_state_stays_when_it_is_the_only_one_left(menv):
    # api active; the later local fallback is unavailable too
    put_api(menv, apiKey=KEY)
    menv.client.put("/api/model", json={"name": "api"})
    menv.model_path.unlink()
    menv.tester.result = ApiTestResult(
        "error", "Key rejected",
        "api.example.test rejected the API key (HTTP 401). Enter a valid key in the API settings.")
    menv.client.post("/api/model/refresh")
    new_ws(menv)
    r = menv.client.post("/api/questions", json={"text": "q"})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "api (fake) is unavailable: api.example.test rejected the API key (HTTP 401). "
        "Enter a valid key in the API settings.")


def test_refresh_recreates_providers_when_none_exist(tmp_path):
    calls = {"n": 0}
    holder: dict = {}

    def factory():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("no providers yet")
        return {"local": holder["e"].local, "api": holder["e"].api}

    e = holder["e"] = make_env(tmp_path, providers=factory, env_key=KEY)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        state = client.get("/api/state").json()
        assert state["model"] is None
        assert state["warnings"] == [
            "test warning", "Model providers could not be created: no providers yet"]
        assert calls["n"] == 1

        r = client.post("/api/model/refresh")                # factory fails again
        assert r.status_code == 200 and r.json()["model"] is None
        assert calls["n"] == 2
        assert r.json()["warnings"].count(
            "Model providers could not be created: no providers yet") == 1

        r = client.post("/api/model/refresh")                # now it works
        assert r.status_code == 200
        model = r.json()["model"]
        assert model is not None and model["active"] == "local"
        assert [p["name"] for p in model["providers"]] == ["local", "api"]
        assert r.json()["warnings"] == ["test warning"]
        assert calls["n"] == 3
        assert e.api.applied and e.api.applied[-1][0] == KEY   # settings reached the new provider

        client.post("/api/model/refresh")
        assert calls["n"] == 3                               # providers exist: no re-creation
        new_ws(e)
        assert client.post("/api/questions", json={"text": "q"}).status_code == 200


def test_empty_provider_dict_counts_as_none(tmp_path):
    e = make_env(tmp_path, providers=lambda: {})
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        assert client.get("/api/state").json()["model"] is None
        new_ws_resp = client.post("/api/workspaces", json={"name": "A"})
        assert new_ws_resp.status_code == 200
        r = client.post("/api/questions", json={"text": "hi"})
        assert r.status_code == 409 and "model providers" in r.json()["detail"]
        assert client.put("/api/model", json={"name": "local"}).status_code == 400


def test_refresh_does_not_hold_the_service_lock_during_the_network_test(menv):
    menv.settings.update(api_key=KEY)
    entered, gate = threading.Event(), threading.Event()

    def slow(endpoint, key):
        entered.set()
        assert gate.wait(10), "gate never released"
        return READY

    menv.service._api_tester = slow
    worker = threading.Thread(target=menv.service.refresh_model, daemon=True)
    worker.start()
    try:
        assert entered.wait(5)
        assert menv.service._lock.acquire(timeout=1), "refresh holds the service lock"
        menv.service._lock.release()
        new_ws(menv)
        done = {}
        t = threading.Thread(
            target=lambda: done.update(r=menv.client.post("/api/questions", json={"text": "q"})),
            daemon=True)
        t.start()
        t.join(5)
        assert done["r"].status_code == 200          # a question can start meanwhile
        assert menv.client.get("/api/state").status_code == 200
    finally:
        gate.set()
        worker.join(5)
    assert api_status(menv)["state"] == "ready"


def test_tester_that_raises_is_reported_without_the_exception_text(menv, caplog):
    caplog.set_level(logging.DEBUG)
    menv.tester.raises = RuntimeError(f"boom with {KEY}")
    r = put_api(menv, apiKey=KEY)
    assert r.status_code == 200
    st = next(p for p in r.json()["model"]["providers"] if p["name"] == "api")
    assert (st["state"], st["title"]) == ("error", "Cannot reach server")
    assert KEY not in r.text and KEY not in caplog.text


def test_tester_that_echoes_the_key_is_scrubbed(menv):
    menv.tester.result = ApiTestResult("error", f"Key rejected {KEY}", f"The server said: {KEY}")
    r = put_api(menv, apiKey=KEY)
    assert KEY not in r.text
    assert KEY not in menv.client.get("/api/state").text


# ── 409 wording ───────────────────────────────────────────────────────

def test_ask_409_uses_label_and_status_detail(tmp_path):
    e = make_env(tmp_path, model_file=False)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)
        new_ws(e)
        r = client.post("/api/questions", json={"text": "q"})
        assert r.status_code == 409
        assert r.json()["detail"] == (
            f"local (fake) is unavailable: No GGUF file at {e.model_path}. "
            "Put one there, then press Re-check.")


def test_set_model_409_uses_label_and_status_detail(menv):
    r = menv.client.put("/api/model", json={"name": "api"})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "api (fake) is unavailable: No API key is set. Enter your key in the API "
        "settings, or set the AGNES_API_KEY environment variable.")
    r = menv.client.put("/api/model", json={"name": "gpt"})
    assert r.status_code == 400 and "gpt" in r.json()["detail"]
    menv.model_path.unlink()
    r = menv.client.put("/api/model", json={"name": "local"})
    assert r.status_code == 409
    assert r.json()["detail"].startswith("local (fake) is unavailable: No GGUF file at ")


def test_set_model_409_for_a_rejected_key(menv):
    menv.tester.result = ApiTestResult("error", "Key rejected", "Rejected. Fix the key.")
    put_api(menv, apiKey=KEY)
    r = menv.client.put("/api/model", json={"name": "api"})
    assert r.status_code == 409
    assert r.json()["detail"] == "api (fake) is unavailable: Rejected. Fix the key."


def test_unverified_api_is_selectable(menv):
    menv.settings.update(api_key=KEY)           # key set, never tested
    assert menv.client.put("/api/model", json={"name": "api"}).status_code == 200


# ── warnings ──────────────────────────────────────────────────────────

def test_local_model_warning_is_filtered_and_others_kept(tmp_path):
    e = make_env(tmp_path)
    e.service._warnings_provider = lambda: [
        "No input audio device found — live recording unavailable",
        f"LLM model not found at {e.model_path} — Q&A will not work",
        "CUDA not available — ASR and embeddings will run on CPU (slow).",
    ]
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        assert client.get("/api/state").json()["warnings"] == [
            "No input audio device found — live recording unavailable",
            "CUDA not available — ASR and embeddings will run on CPU (slow).",
        ]


# ── startup test ──────────────────────────────────────────────────────

def test_startup_test_runs_in_the_background_when_a_key_is_set(tmp_path):
    e = make_env(tmp_path, env_key=KEY)
    entered, gate = threading.Event(), threading.Event()

    def slow(endpoint, key):
        entered.set()
        assert gate.wait(10)
        return READY

    e.service._api_tester = slow
    try:
        with TestClient(e.app, base_url=BASE) as client:
            e.client = client
            wait_for(lambda: e.service.ready)
            assert entered.wait(5)
            assert api_status(e)["title"] == "Key saved, not tested"   # readiness not blocked
            assert client.post("/api/workspaces", json={"name": "A"}).status_code == 200
            gate.set()
            wait_for(lambda: api_status(e)["state"] == "ready", what="startup test result")
    finally:
        gate.set()


def test_no_startup_test_without_a_key(tmp_path):
    e = make_env(tmp_path, env_key="yourkey")
    with TestClient(e.app, base_url=BASE):
        wait_for(lambda: e.service.ready)
        time.sleep(0.3)
        assert e.tester.calls == []


def test_shutdown_does_not_wait_for_a_running_startup_test(tmp_path):
    e = make_env(tmp_path, env_key=KEY)
    entered, gate = threading.Event(), threading.Event()

    def stuck(endpoint, key):
        entered.set()
        gate.wait(10)
        return READY

    e.service._api_tester = stuck
    t0 = time.monotonic()
    try:
        with TestClient(e.app, base_url=BASE):
            wait_for(lambda: e.service.ready)
            assert entered.wait(5)
        assert time.monotonic() - t0 < 8
    finally:
        gate.set()
    time.sleep(0.1)       # the daemon thread finishes quietly after shutdown


# ── real provider class ───────────────────────────────────────────────

def test_real_provider_apply_changes_what_the_next_request_uses(monkeypatch):
    sent: list = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def __iter__(self):
            return iter([b'data: {"choices": [{"delta": {"content": "Hi"}}]}\n', b"data: [DONE]\n"])

    def fake_urlopen(req, context=None):
        sent.append((req.full_url, req.get_header("Authorization"), json.loads(req.data)["model"]))
        return Resp()

    monkeypatch.setattr("assistant.model_provider.urlopen", fake_urlopen)
    p = RealKeyAgnesProvider()
    assert isinstance(p, AgnesAPIProvider)
    p.apply("", "https://one.example.test/chat/completions", "m1")
    assert p.is_available() is False
    p.apply(KEY, "https://one.example.test/chat/completions", "m1")
    assert p.is_available() is True and p.label == "api (m1)"
    assert list(p.generate("[Role]\nx\n[Task]\ny")) == ["Hi"]
    p.apply(KEY + "2", "https://two.example.test/chat/completions", "m2")
    assert list(p.generate("p")) == ["Hi"]
    assert sent == [
        ("https://one.example.test/chat/completions", f"Bearer {KEY}", "m1"),
        ("https://two.example.test/chat/completions", f"Bearer {KEY}2", "m2"),
    ]
    p.apply("yourkey", "https://two.example.test/chat/completions", "m2")
    assert p.is_available() is False


# ── the key must never leave the server ───────────────────────────────

def test_key_never_appears_in_any_response_frame_event_or_log(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    e = make_env(tmp_path)
    seen: list[str] = []
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready)

        def rec(r):
            seen.append(f"{r.status_code} {r.text}")
            return r

        def until(ws, pred, timeout=5.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                msg = ws_recv(ws, timeout=max(0.1, deadline - time.monotonic()))
                seen.append(json.dumps(msg, ensure_ascii=False))
                if pred(msg):
                    return msg
            pytest.fail("timed out waiting for a websocket frame")

        def state_where(cond):
            return lambda m: m["type"] == "state" and m["data"]["model"] and cond(m["data"]["model"])

        with client.websocket_connect(WS_URL) as ws:
            until(ws, lambda m: m["type"] == "state")
            rec(client.post("/api/workspaces", json={"name": "Leak check"}))
            until(ws, lambda m: m["type"] == "state" and m["data"]["workspaces"])

            r = rec(put_api(e, apiKey=KEY))
            assert r.status_code == 200
            until(ws, state_where(lambda mdl: mdl["apiConfig"]["hasKey"]))
            assert KEY in e.settings_path.read_text(encoding="utf-8")   # stored, but only there

            rec(client.get("/api/state"))
            rec(client.post("/api/model/refresh"))
            rec(client.put("/api/model", json={"name": "api"}))
            until(ws, state_where(lambda mdl: mdl["active"] == "api"))
            rec(client.post("/api/questions", json={"text": "what?"}))
            until(ws, lambda m: m["type"] == "answer")

            e.tester.raises = RuntimeError(f"connection blew up for {KEY}")
            rec(client.post("/api/model/refresh"))
            until(ws, state_where(lambda mdl: any(
                p["name"] == "api" and p["state"] == "error" for p in mdl["providers"])))
            e.tester.raises = None
            e.tester.result = ApiTestResult("error", f"Key rejected {KEY}", f"Server said {KEY}")
            rec(client.post("/api/model/refresh"))

            for body in (
                {"apiKey": KEY + " x"},
                {"apiKey": KEY, "endpoint": "http://example.com/x"},
                {"apiKey": KEY, "model": ""},
                {"apiKey": KEY, "clearKey": True},
                {"apiKey": [KEY]},
                {"apiKey": KEY * 30},
            ):
                assert rec(put_api(e, **body)).status_code == 422
            for raw in (f'{{"apiKey": "{KEY}"', f'["{KEY}"]'):
                rec(client.put("/api/model/api", content=raw,
                               headers={"Content-Type": "application/json"}))

            rec(put_api(e, clearKey=True))
            until(ws, state_where(lambda mdl: not mdl["apiConfig"]["hasKey"]))

    blob = "\n".join(seen)
    assert len(seen) > 20
    assert KEY not in blob
    assert KEY not in json.dumps(drain(e.events), ensure_ascii=False)
    assert KEY not in caplog.text
    assert all(KEY not in rec_.getMessage() for rec_ in caplog.records)
    assert KEY not in e.settings_path.read_text(encoding="utf-8")     # cleared again


def test_key_hint_is_the_only_trace_in_state(menv):
    put_api(menv, apiKey=KEY)
    text = menv.client.get("/api/state").text
    assert KEY not in text and KEY_HINT in text
    assert KEY[:-4] not in text
