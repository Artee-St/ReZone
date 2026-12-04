"""Tests for the web backend (assistant.service + assistant.server) using fakes.

No model downloads, no microphone, no GPU: IndexPipeline, AudioPipeline,
FileIngestion and the model providers are replaced by in-process fakes. These
tests never import assistant.indexer, so chromadb and sentence-transformers
are not loaded.
"""
from __future__ import annotations

import io
import json
import queue
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from assistant.model_provider import ModelProvider, RAGCancelled
from assistant.server import allowed_origins, create_app
from assistant.service import (
    ApiTestResult, RealKeyAgnesProvider, ReZoneService, UnsupportedFileError,
    export_filename, has_real_api_key, merge_source, render_export,
    sanitize_upload_name,
)
from assistant.settings import SettingsStore
from assistant.workspace import WorkspaceManager

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
WS_URL = f"ws://127.0.0.1:{PORT}/ws"  # TestClient would default Host to "testserver"
EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".opus"}
T0 = 1_700_000_000.5  # an epoch timestamp, as IndexMessage.timestamp carries


# ── fakes ─────────────────────────────────────────────────────────────

class FakeIndexer:
    def __init__(self, on_index, start_gate=None):
        self._on_index = on_index
        self._start_gate = start_gate
        self.queue = queue.Queue()
        self.started = False
        self.stopped = False
        self.collections: set[str] = set()
        self.deleted: list[str] = []
        self.docs: dict[str, list[tuple[str, float]]] = {}

    def start(self):
        if self._start_gate is not None:
            assert self._start_gate.wait(10), "start gate never released"
        self.started = True

    def stop(self):
        self.stopped = True

    def get_or_create_collection(self, ws_id):
        self.collections.add(ws_id)

    def delete_collection(self, ws_id):
        self.deleted.append(ws_id)
        self.collections.discard(ws_id)

    def query(self, ws_id, text, n_results=5):
        # With nothing indexed RAGPipeline never calls the model; give it a passage.
        docs = self.docs.get(ws_id) or [("Default passage.", T0)]
        return {
            "ids": [[f"{ws_id}_{i}" for i in range(len(docs))]],
            "documents": [[d for d, _ in docs]],
            "distances": [[0.1 * (i + 1) for i in range(len(docs))]],
            "metadatas": [[{"t": t} for _, t in docs]],
        }

    def index(self, ws_id, text, t=T0, source="live"):
        """What the index thread does after a chunk is stored."""
        self.docs.setdefault(ws_id, []).append((text, t))
        self._on_index(ws_id, {"text": text, "t": t, "source": source, "duration": 1.0})


class FakeAudio:
    def __init__(self):
        self.is_recording = False
        self.start_calls = 0
        self.stop_calls = 0
        self.fail_with: Exception | None = None

    def start(self):
        self.start_calls += 1
        if self.fail_with:
            self.is_recording = True  # the real start() sets this before opening the mic
            raise self.fail_with
        self.is_recording = True

    def stop(self):
        self.stop_calls += 1
        self.is_recording = False


class FakeFileIngest:
    SUPPORTED_EXTENSIONS = EXTS

    def __init__(self):
        self.is_running = False
        self.progress = 0.0
        self.current_file = ""
        self.calls: list[tuple[str, str]] = []
        self.seen_bytes: dict[str, bytes] = {}

    def ingest(self, filepath, workspace_id):
        if self.is_running:
            raise RuntimeError("Ingestion already in progress")
        self.calls.append((filepath, workspace_id))
        self.seen_bytes[filepath] = Path(filepath).read_bytes()
        self.is_running = True
        self.progress = 0.0
        self.current_file = Path(filepath).name

    def finish(self):
        self.progress = 1.0
        self.current_file = ""
        self.is_running = False


class FakeProvider(ModelProvider):
    def __init__(self, label="fake", available=True):
        self._label = label
        self._available = available
        self.gate = threading.Event()
        self.gate.set()
        self.calls: list[str] = []
        self.fail_with: Exception | None = None

    @property
    def label(self):
        return self._label

    def is_available(self):
        return self._available

    def generate(self, prompt, cancel_event=None):
        self.calls.append(prompt)
        deadline = time.monotonic() + 10
        while not self.gate.is_set():
            if cancel_event is not None and cancel_event.is_set():
                raise RAGCancelled()
            assert time.monotonic() < deadline, "provider gate never released"
            time.sleep(0.005)
        if self.fail_with:
            raise self.fail_with
        yield "The "
        yield "answer."


class FakeApiProvider(FakeProvider):
    """API provider fake: records what ``apply`` was given (never printed)."""

    def __init__(self, label="api (fake)", available=False):
        super().__init__(label, available)
        self.applied: list[tuple[str, str, str]] = []

    def apply(self, key, endpoint, model):
        self.applied.append((key, endpoint, model))


class FakeTester:
    """Connection test stand-in: no network. Records (endpoint, key) calls."""

    def __init__(self):
        self.result = ApiTestResult("ready", "Connected", "Connected to the fake server.")
        self.calls: list[tuple[str, str]] = []
        self.raises: Exception | None = None

    def __call__(self, endpoint, key):
        self.calls.append((endpoint, key))
        if self.raises:
            raise self.raises
        return self.result


class Env:
    pass


def wait_for(pred, timeout=5.0, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.01)
    pytest.fail(f"timed out waiting for {what}")


def next_event(events: "queue.Queue", types, timeout=5.0):
    """Next service event whose type is in ``types`` (others are dropped)."""
    if isinstance(types, str):
        types = (types,)
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            pytest.fail(f"timed out waiting for event {types}")
        try:
            ev = events.get(timeout=left)
        except queue.Empty:
            pytest.fail(f"timed out waiting for event {types}")
        if ev["type"] in types:
            return ev


def make_env(tmp_path, *, providers=None, start_gate=None, wait_ready=True,
             model_file=True, env_key=""):
    env = Env()
    env.local = FakeProvider("local (fake)", available=True)
    env.api = FakeApiProvider()
    env.model_path = tmp_path / "models" / "fake.gguf"
    env.model_path.parent.mkdir(parents=True, exist_ok=True)
    if model_file:
        env.model_path.write_bytes(b"gguf")
    env.settings_path = tmp_path / "settings.json"
    env.settings = SettingsStore(env.settings_path, env_key=lambda: env_key)
    env.tester = FakeTester()
    env.audio = FakeAudio()
    env.ingest = FakeFileIngest()
    env.indexers: list[FakeIndexer] = []
    env.ws_dir = tmp_path / "workspaces"
    env.uploads = tmp_path / "uploads"

    def indexer_factory(on_index):
        ix = FakeIndexer(on_index, start_gate)
        env.indexers.append(ix)
        return ix

    if providers is None:
        providers = lambda: {"local": env.local, "api": env.api}  # noqa: E731

    env.service = ReZoneService(
        indexer_factory=indexer_factory,
        audio_factory=lambda q, get_ws: env.audio,
        file_ingest_factory=lambda q, get_ws: env.ingest,
        providers_factory=providers,
        ws_manager=WorkspaceManager(env.ws_dir),
        warnings_provider=lambda: ["test warning"],
        uploads_dir=env.uploads,
        settings=env.settings,
        api_tester=env.tester,
        local_model_path=env.model_path,
    )
    env.service.INGEST_SETTLE = 0.0
    env.service.INGEST_EMPTY_SETTLE = 0.0
    env.events = queue.Queue()
    env.service.add_listener(env.events.put)
    env.app = create_app(env.service, port=PORT, frontend_dist=tmp_path / "no-dist")
    return env


@pytest.fixture
def env(tmp_path):
    e = make_env(tmp_path)
    with TestClient(e.app, base_url=BASE) as client:
        e.client = client
        wait_for(lambda: e.service.ready, what="service start")
        e.indexer = e.indexers[0]
        yield e


def new_ws(env, name="CS 301") -> dict:
    r = env.client.post("/api/workspaces", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


def metadata(env) -> dict:
    return json.loads((env.ws_dir / "metadata.json").read_text(encoding="utf-8"))


# ── state ─────────────────────────────────────────────────────────────

def test_state_shape_empty(env):
    r = env.client.get("/api/state")
    assert r.status_code == 200
    assert r.json() == {
        "workspaces": [],
        "activeId": None,
        "scopeIds": [],
        "recording": False,
        "processing": False,
        "queue": [],
        "model": {
            "active": "local", "label": "local (fake)", "available": ["local"],
            "providers": [
                {"name": "local", "state": "ready", "available": True,
                 "title": "Ready",
                 "detail": f"The local model file was found at {env.model_path}.",
                 "checkedAt": None},
                {"name": "api", "state": "unconfigured", "available": False,
                 "title": "No API key",
                 "detail": "No API key is set. Enter your key in the API settings, "
                           "or set the AGNES_API_KEY environment variable.",
                 "checkedAt": None},
            ],
            "apiConfig": {
                "endpoint": env.settings.effective().endpoint,
                "model": env.settings.effective().model,
                "hasKey": False, "keyHint": "", "keySource": "none",
            },
        },
        "fileProgress": None,
        "warnings": ["test warning"],
    }


def test_state_uses_camel_case_workspace_keys(env):
    ws = new_ws(env)
    assert set(ws) == {"id", "name", "createdAt", "source", "chunkCount"}
    assert ws["source"] == "none" and ws["chunkCount"] == 0
    assert isinstance(ws["createdAt"], float)
    state = env.client.get("/api/state").json()
    assert state["workspaces"] == [ws]
    assert state["activeId"] == ws["id"]


def test_model_falls_back_to_api_when_local_missing(tmp_path):
    e = make_env(tmp_path, model_file=False, env_key="sk-env-key-1234")
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        model = client.get("/api/state").json()["model"]
    assert (model["active"], model["label"], model["available"]) == (
        "api", "api (fake)", ["api"])


def test_model_null_when_no_provider_could_be_created(tmp_path):
    def boom():
        raise RuntimeError("no providers")

    e = make_env(tmp_path, providers=boom)
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        state = client.get("/api/state").json()
        assert state["model"] is None
        assert any("no providers" in w for w in state["warnings"])
        client.post("/api/workspaces", json={"name": "A"})
        r = client.post("/api/questions", json={"text": "hi"})
        assert r.status_code == 409


# ── workspaces ────────────────────────────────────────────────────────

def test_create_workspace_activates_starts_recording_and_persists(env):
    ws = new_ws(env, "Physics")
    assert ws["name"] == "Physics"
    assert ws["id"] in env.indexer.collections
    wait_for(lambda: env.audio.is_recording, what="recording to start")
    assert env.client.get("/api/state").json()["recording"] is True
    assert ws["id"] in metadata(env)["workspaces"]
    assert metadata(env)["last_active"] == ws["id"]


def test_create_workspace_suffixes_duplicate_name(env):
    first = new_ws(env, "Math")
    second = new_ws(env, "Math")
    assert first["name"] == "Math"
    assert second["name"] == "Math (2)"


def test_create_workspace_rejects_blank_name(env):
    assert env.client.post("/api/workspaces", json={"name": "   "}).status_code == 422
    assert env.client.post("/api/workspaces", json={}).status_code == 422
    body = env.client.post("/api/workspaces", json={"name": ""}).json()
    assert isinstance(body["detail"], str)


def test_rename_workspace(env):
    ws = new_ws(env, "Old")
    r = env.client.patch(f"/api/workspaces/{ws['id']}", json={"name": "New"})
    assert r.status_code == 200
    assert r.json()["name"] == "New" and r.json()["id"] == ws["id"]
    assert metadata(env)["workspaces"][ws["id"]]["name"] == "New"


def test_rename_to_taken_name_is_409(env):
    a = new_ws(env, "A")
    new_ws(env, "B")
    r = env.client.patch(f"/api/workspaces/{a['id']}", json={"name": "B"})
    assert r.status_code == 409
    assert "B" in r.json()["detail"]
    assert env.client.get("/api/state").json()["workspaces"][0]["name"] == "A"


def test_rename_to_own_name_is_ok_and_unknown_id_is_404(env):
    a = new_ws(env, "A")
    assert env.client.patch(f"/api/workspaces/{a['id']}", json={"name": "A"}).status_code == 200
    assert env.client.patch("/api/workspaces/nope", json={"name": "Z"}).status_code == 404


def test_activate_workspace(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    assert env.client.get("/api/state").json()["activeId"] == b["id"]
    r = env.client.post(f"/api/workspaces/{a['id']}/activate")
    assert r.status_code == 200
    assert r.json()["activeId"] == a["id"]
    assert metadata(env)["last_active"] == a["id"]
    assert env.client.post("/api/workspaces/nope/activate").status_code == 404


def test_delete_workspace_removes_collection_scope_and_persists(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    env.client.put("/api/scope", json={"ids": [a["id"], b["id"]]})
    r = env.client.delete(f"/api/workspaces/{a['id']}")
    assert r.status_code == 200
    state = r.json()
    assert [w["id"] for w in state["workspaces"]] == [b["id"]]
    assert state["scopeIds"] == [b["id"]]
    assert a["id"] in env.indexer.deleted
    assert list(metadata(env)["workspaces"]) == [b["id"]]
    assert env.client.delete(f"/api/workspaces/{a['id']}").status_code == 404


def test_delete_active_workspace_moves_active(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    state = env.client.delete(f"/api/workspaces/{b['id']}").json()
    assert state["activeId"] == a["id"]
    state = env.client.delete(f"/api/workspaces/{a['id']}").json()
    assert state["activeId"] is None and state["workspaces"] == []


# ── scope ─────────────────────────────────────────────────────────────

def test_scope_ids_all_and_reset(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    r = env.client.put("/api/scope", json={"ids": [a["id"]]})
    assert r.status_code == 200 and r.json()["scopeIds"] == [a["id"]]
    r = env.client.put("/api/scope", json={"all": True})
    assert sorted(r.json()["scopeIds"]) == sorted([a["id"], b["id"]])
    r = env.client.put("/api/scope", json={"ids": []})
    assert r.json()["scopeIds"] == []


def test_scope_rejects_unknown_id_and_empty_body(env):
    new_ws(env)
    assert env.client.put("/api/scope", json={"ids": ["nope"]}).status_code == 404
    assert env.client.put("/api/scope", json={}).status_code == 422
    assert env.client.get("/api/state").json()["scopeIds"] == []


# ── model ─────────────────────────────────────────────────────────────

def test_model_unknown_is_400(env):
    r = env.client.put("/api/model", json={"name": "gpt"})
    assert r.status_code == 400
    assert "gpt" in r.json()["detail"]


def test_model_unavailable_is_409(env):
    r = env.client.put("/api/model", json={"name": "api"})
    assert r.status_code == 409
    assert r.json()["detail"].startswith("api (fake) is unavailable: ")
    assert "No API key is set" in r.json()["detail"]
    assert env.client.get("/api/state").json()["model"]["active"] == "local"

    env.model_path.unlink()
    r = env.client.put("/api/model", json={"name": "local"})
    assert r.status_code == 409
    assert r.json()["detail"] == (
        f"local (fake) is unavailable: No GGUF file at {env.model_path}. "
        "Put one there, then press Re-check."
    )


def test_model_switch_succeeds_and_changes_provider(env):
    env.settings.update(api_key="sk-test-key-1234")
    r = env.client.put("/api/model", json={"name": "API"})
    assert r.status_code == 200
    model = r.json()["model"]
    assert (model["active"], model["label"], model["available"]) == (
        "api", "api (fake)", ["local", "api"])
    new_ws(env)
    env.client.post("/api/questions", json={"text": "q"})
    wait_for(lambda: env.api.calls, what="api provider call")
    assert env.local.calls == []


def test_api_provider_needs_a_real_key():
    assert not has_real_api_key("")
    assert not has_real_api_key(None)
    assert not has_real_api_key("yourkey")
    assert not has_real_api_key("  yourkey ")
    assert has_real_api_key("sk-123")
    assert not RealKeyAgnesProvider(api_key="yourkey").is_available()
    assert RealKeyAgnesProvider(api_key="sk-123").is_available()


# ── recording ─────────────────────────────────────────────────────────

def test_recording_needs_active_workspace(env):
    r = env.client.put("/api/recording", json={"on": True})
    assert r.status_code == 409
    assert env.audio.start_calls == 0


def test_recording_on_and_off(env):
    new_ws(env)
    wait_for(lambda: env.audio.is_recording)
    r = env.client.put("/api/recording", json={"on": False})
    assert r.status_code == 200 and r.json()["recording"] is False
    r = env.client.put("/api/recording", json={"on": True})
    assert r.json()["recording"] is True
    assert env.audio.start_calls == 2
    # already on: no second start
    env.client.put("/api/recording", json={"on": True})
    assert env.audio.start_calls == 2


def test_recording_start_failure_is_reported_and_rolled_back(env):
    new_ws(env)
    wait_for(lambda: env.audio.is_recording)
    env.client.put("/api/recording", json={"on": False})
    env.audio.fail_with = RuntimeError("no microphone")
    r = env.client.put("/api/recording", json={"on": True})
    assert r.status_code == 500
    assert "no microphone" in r.json()["detail"]
    assert env.client.get("/api/state").json()["recording"] is False


# ── questions ─────────────────────────────────────────────────────────

def test_question_needs_workspace(env):
    r = env.client.post("/api/questions", json={"text": "hello?"})
    assert r.status_code == 409
    assert "workspace" in r.json()["detail"].lower()


def test_question_validation(env):
    new_ws(env)
    assert env.client.post("/api/questions", json={"text": "   "}).status_code == 422
    assert env.client.post("/api/questions", json={}).status_code == 422


def test_question_runs_immediately_and_answer_echoes_id(env):
    ws = new_ws(env, "Bio")
    env.indexer.index(ws["id"], "Cells divide by mitosis.", t=T0)
    r = env.client.post("/api/questions", json={"text": "What divides?"})
    assert r.status_code == 200
    qid = r.json()["id"]
    assert isinstance(qid, str) and qid

    ev = next_event(env.events, "answer")
    assert ev["id"] == qid
    assert ev["text"] == "The answer."
    assert ev["scopeNames"] == ["Bio"]
    assert ev["sources"] == [{"workspace": "Bio", "text": "Cells divide by mitosis.", "t": T0}]
    wait_for(lambda: not env.client.get("/api/state").json()["processing"])


def test_questions_queue_and_run_in_order(env):
    ws = new_ws(env)
    env.local.gate.clear()
    q1 = env.client.post("/api/questions", json={"text": "first"}).json()["id"]
    wait_for(lambda: len(env.local.calls) == 1)
    q2 = env.client.post("/api/questions", json={"text": "second"}).json()["id"]
    q3 = env.client.post("/api/questions", json={"text": "third"}).json()["id"]
    assert len({q1, q2, q3}) == 3

    state = env.client.get("/api/state").json()
    assert state["processing"] is True
    assert state["queue"] == [{"text": "second"}, {"text": "third"}]

    env.local.gate.set()
    ids = [next_event(env.events, "answer")["id"] for _ in range(3)]
    assert ids == [q1, q2, q3]
    wait_for(lambda: env.client.get("/api/state").json()["queue"] == [])
    wait_for(lambda: not env.client.get("/api/state").json()["processing"])
    assert ws["id"]


def test_queued_question_keeps_scope_from_enqueue_time(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    env.client.put("/api/scope", json={"ids": [a["id"]]})
    env.local.gate.clear()
    env.client.post("/api/questions", json={"text": "first"})
    wait_for(lambda: len(env.local.calls) == 1)
    env.client.post("/api/questions", json={"text": "second"})  # scope = A
    env.client.put("/api/scope", json={"ids": [b["id"]]})       # changed afterwards
    env.local.gate.set()
    assert next_event(env.events, "answer")["scopeNames"] == ["A"]
    assert next_event(env.events, "answer")["scopeNames"] == ["A"]


def test_cancel_in_progress_question_then_next_starts(env):
    new_ws(env)
    env.local.gate.clear()
    q1 = env.client.post("/api/questions", json={"text": "slow"}).json()["id"]
    wait_for(lambda: len(env.local.calls) == 1)
    q2 = env.client.post("/api/questions", json={"text": "next"}).json()["id"]

    r = env.client.post("/api/cancel")
    assert r.status_code == 200
    ev = next_event(env.events, "answer_cancelled")
    assert ev == {"type": "answer_cancelled", "id": q1}

    wait_for(lambda: len(env.local.calls) == 2, what="queued question to start")
    state = env.client.get("/api/state").json()
    assert state["processing"] is True and state["queue"] == []

    env.local.gate.set()
    assert next_event(env.events, "answer")["id"] == q2


def test_cancel_when_idle_is_harmless(env):
    new_ws(env)
    r = env.client.post("/api/cancel")
    assert r.status_code == 200 and r.json()["processing"] is False


def test_rag_exception_becomes_answer_error_and_queue_continues(env):
    new_ws(env)
    env.local.gate.clear()
    env.local.fail_with = ValueError("model exploded")
    q1 = env.client.post("/api/questions", json={"text": "one"}).json()["id"]
    wait_for(lambda: len(env.local.calls) == 1)
    q2 = env.client.post("/api/questions", json={"text": "two"}).json()["id"]
    env.local.gate.set()
    ev = next_event(env.events, "answer_error")
    assert ev == {"type": "answer_error", "id": q1, "message": "model exploded"}
    ev2 = next_event(env.events, "answer_error")
    assert ev2["id"] == q2
    wait_for(lambda: not env.client.get("/api/state").json()["processing"])


def test_queued_question_for_deleted_workspace_is_skipped(env):
    a = new_ws(env, "A")
    b = new_ws(env, "B")
    env.client.put("/api/scope", json={"ids": [a["id"]]})
    env.local.gate.clear()
    env.client.post("/api/questions", json={"text": "first"})
    wait_for(lambda: len(env.local.calls) == 1)
    q2 = env.client.post("/api/questions", json={"text": "doomed"}).json()["id"]
    env.client.delete(f"/api/workspaces/{a['id']}")
    env.client.put("/api/scope", json={"ids": [b["id"]]})
    q3 = env.client.post("/api/questions", json={"text": "fine"}).json()["id"]
    env.local.gate.set()

    next_event(env.events, "answer")  # first
    sysev = next_event(env.events, "system")
    assert sysev["level"] == "info" and "skipped" in sysev["text"].lower()
    err = next_event(env.events, "answer_error")
    assert err["id"] == q2
    assert next_event(env.events, "answer")["id"] == q3
    assert len(env.local.calls) == 2  # the doomed question never reached the model


# ── transcript and export ─────────────────────────────────────────────

def test_transcript_entries_pass_epoch_t_through(env):
    ws = new_ws(env)
    env.indexer.index(ws["id"], "Hello class.", t=T0, source="live")
    env.indexer.index(ws["id"], "From a file.", t=T0 + 5, source="file:lec.mp3")
    r = env.client.get(f"/api/workspaces/{ws['id']}/transcript")
    assert r.status_code == 200
    assert r.json() == [
        {"text": "Hello class.", "t": T0, "source": "live"},
        {"text": "From a file.", "t": T0 + 5, "source": "file:lec.mp3"},
    ]
    state = env.client.get("/api/state").json()
    assert state["workspaces"][0]["source"] == "both"
    assert state["workspaces"][0]["chunkCount"] == 2
    assert env.client.get("/api/workspaces/nope/transcript").status_code == 404


def test_export_404_when_empty_and_matches_tui_format(env):
    ws = new_ws(env, "Week 1")
    assert env.client.get(f"/api/workspaces/{ws['id']}/export").status_code == 404

    env.indexer.index(ws["id"], "First line.", t=65)
    env.indexer.index(ws["id"], "Second line.", t=3725)
    r = env.client.get(f"/api/workspaces/{ws['id']}/export")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/markdown")
    assert 'filename="Week 1.md"' in r.headers["content-disposition"]
    lines = r.text.split("\n")
    assert lines[0] == "# Week 1"
    assert lines[2].startswith("Exported: ")
    time.strptime(lines[2][len("Exported: "):], "%Y-%m-%d %H:%M:%S")
    assert lines[4] == "**[00:01:05]** First line."
    assert lines[6] == "**[01:02:05]** Second line."
    assert r.text.endswith("Second line.\n\n")


def test_export_filename_is_sanitized(env):
    ws = new_ws(env, '../../etc/pass"wd\r\nX-Evil: 1')
    env.indexer.index(ws["id"], "Some text here.")
    r = env.client.get(f"/api/workspaces/{ws['id']}/export")
    disp = r.headers["content-disposition"]
    assert "/" not in disp.split("filename=")[1].split(";")[0]
    assert "\n" not in disp and "\r" not in disp
    assert "x-evil" not in {k.lower() for k in r.headers}
    assert export_filename('a/b\\c:*?"<>|d') == "abcd.md"
    assert export_filename("///") == "transcript.md"


def test_render_export_matches_tui_text():
    text = render_export("Intro", [{"text": "Hi.", "t": 3661}, {"text": "Bye."}])
    head, _, rest = text.partition("\n\n")
    assert head == "# Intro"
    assert rest.split("\n\n", 1)[1] == "**[01:01:01]** Hi.\n\n**[00:00:00]** Bye.\n\n"


# ── uploads ───────────────────────────────────────────────────────────

def _upload(env, ws_id, name, data=b"RIFFfake", ctype="audio/wav"):
    return env.client.post(
        f"/api/workspaces/{ws_id}/upload", files={"file": (name, io.BytesIO(data), ctype)}
    )


def test_upload_rejects_unsupported_extension_415(env):
    ws = new_ws(env)
    for name in ("evil.exe", "notes.txt", "noext", "archive.mp3.zip", ".mp3x"):
        r = _upload(env, ws["id"], name)
        assert r.status_code == 415, name
        assert isinstance(r.json()["detail"], str)
    assert env.ingest.calls == []


def test_upload_unknown_workspace_404(env):
    assert _upload(env, "nope", "a.mp3").status_code == 404


def test_upload_saves_under_uploads_and_starts_ingestion(env):
    ws = new_ws(env)
    r = _upload(env, ws["id"], "Lecture 1.MP3", data=b"audio-bytes")
    assert r.status_code == 200
    assert r.json() == {"file": "Lecture 1.mp3"}
    (path, ws_id), = env.ingest.calls
    assert ws_id == ws["id"]
    p = Path(path).resolve()
    assert env.uploads.resolve() in p.parents
    assert p.name == "Lecture 1.mp3"
    assert env.ingest.seen_bytes[path] == b"audio-bytes"

    state = env.client.get("/api/state").json()
    assert state["fileProgress"] == {"file": "Lecture 1.mp3", "progress": 0.0}


def test_upload_never_trusts_client_path(env):
    ws = new_ws(env)
    r = _upload(env, ws["id"], "..\\..\\..\\Windows\\evil.wav")
    assert r.status_code == 200 and r.json() == {"file": "evil.wav"}
    path = Path(env.ingest.calls[0][0]).resolve()
    assert env.uploads.resolve() in path.parents and path.name == "evil.wav"
    env.ingest.finish()
    env.service.tick()

    r = _upload(env, ws["id"], "/etc/../../tmp/pw.mp3")
    assert r.status_code == 200 and r.json() == {"file": "pw.mp3"}
    assert env.uploads.resolve() in Path(env.ingest.calls[1][0]).resolve().parents


def test_upload_conflict_while_running_409(env):
    ws = new_ws(env)
    assert _upload(env, ws["id"], "a.mp3").status_code == 200
    r = _upload(env, ws["id"], "b.mp3")
    assert r.status_code == 409
    assert len(env.ingest.calls) == 1


def test_upload_finished_system_event_and_cleanup(env):
    ws = new_ws(env)
    _upload(env, ws["id"], "talk.mp3")
    path = Path(env.ingest.calls[0][0])
    assert path.exists()

    env.indexer.index(ws["id"], "Spoken words.", source="file:talk.mp3")
    env.ingest.finish()
    env.service.tick()

    ev = next_event(env.events, "system")
    assert ev["level"] == "info" and "talk.mp3" in ev["text"]
    assert not path.exists()
    assert env.client.get("/api/state").json()["fileProgress"] is None
    # a new upload is accepted again
    assert _upload(env, ws["id"], "next.mp3").status_code == 200


def test_upload_waits_for_queued_chunks_before_finishing(env):
    ws = new_ws(env)
    _upload(env, ws["id"], "talk.mp3")
    env.indexer.queue.put(object())          # a segment is still waiting to be indexed
    env.ingest.finish()
    env.service.tick()
    assert env.events.empty() or all(
        e["type"] != "system" for e in list(env.events.queue)
    )
    env.indexer.queue.get()
    env.indexer.index(ws["id"], "Last words.", source="file:talk.mp3")
    env.service.tick()
    assert next_event(env.events, "system")["level"] == "info"


def test_upload_without_transcript_reports_error(env):
    ws = new_ws(env)
    _upload(env, ws["id"], "silent.wav")
    env.ingest.finish()  # FileIngestion swallowed an error: progress 1.0, no chunks
    env.service.tick()
    ev = next_event(env.events, "system")
    assert ev["level"] == "error" and "silent.wav" in ev["text"]
    assert env.client.get("/api/state").json()["fileProgress"] is None


def test_sanitize_upload_name():
    ok = lambda n: sanitize_upload_name(n, EXTS)  # noqa: E731
    assert ok("lecture.mp3") == "lecture.mp3"
    assert ok("My Talk (1).WAV") == "My Talk (1).wav"
    assert ok("C:\\Users\\me\\x.flac") == "x.flac"
    assert ok("/tmp/../y.ogg") == "y.ogg"
    assert ok("we<ird>:na|me?.mp3") == "we_ird__na_me_.mp3"
    assert ok("..mp3") == "upload.mp3"
    assert ok("CON.mp3") == "_CON.mp3"
    assert ok("é日本語.m4a") == "é日本語.m4a"
    assert len(ok("a" * 500 + ".mp3")) <= 104
    for bad in ("x.exe", "x", "", None, "x.mp3.exe", "dir/"):
        with pytest.raises(UnsupportedFileError):
            ok(bad)


def test_merge_source():
    assert merge_source("none", "live") == "live"
    assert merge_source("none", "file:a.mp3") == "file"
    assert merge_source("live", "file:a.mp3") == "both"
    assert merge_source("file", "live") == "both"
    assert merge_source("both", "live") == "both"
    assert merge_source("both", "file:x") == "both"


# ── origin and host checks ────────────────────────────────────────────

@pytest.mark.parametrize("origin", [
    "http://evil.example",
    "http://localhost:3000",
    "http://127.0.0.1:9999",
    "https://localhost:8765",
    "http://localhost.evil.com:8765",
    "http://127.0.0.1:8765.evil.com",
    "null",
])
def test_rest_rejects_foreign_origin(env, origin):
    r = env.client.get("/api/state", headers={"Origin": origin})
    assert r.status_code == 403
    r = env.client.post("/api/workspaces", json={"name": "x"}, headers={"Origin": origin})
    assert r.status_code == 403
    assert env.client.get("/api/state").json()["workspaces"] == []


@pytest.mark.parametrize("origin", [
    "http://localhost:8765", "http://127.0.0.1:8765",
    "http://localhost:5173", "http://127.0.0.1:5173",
])
def test_rest_accepts_local_origins_and_no_origin(env, origin):
    assert env.client.get("/api/state", headers={"Origin": origin}).status_code == 200
    assert env.client.get("/api/state").status_code == 200


def test_rest_rejects_foreign_host_header(env):
    r = env.client.get("/api/state", headers={"Host": "rebind.evil.example:8765"})
    assert r.status_code == 403


def test_websocket_rejects_foreign_origin(env):
    with pytest.raises(WebSocketDisconnect):
        with env.client.websocket_connect(WS_URL, headers={"Origin": "http://evil.example"}) as ws:
            ws.receive_json()


def test_websocket_accepts_vite_origin(env):
    with env.client.websocket_connect(WS_URL, headers={"Origin": "http://localhost:5173"}) as ws:
        assert ws.receive_json()["type"] == "state"


def test_allowed_origins_set():
    assert allowed_origins(8765) == {
        "http://localhost:8765", "http://127.0.0.1:8765",
        "http://localhost:5173", "http://127.0.0.1:5173",
    }


# ── websocket ─────────────────────────────────────────────────────────

def ws_recv(ws, timeout=5.0):
    """receive_json with a timeout (the test session offers none)."""
    box: queue.Queue = queue.Queue()
    threading.Thread(
        target=lambda: box.put(ws.receive_json()), daemon=True
    ).start()
    try:
        return box.get(timeout=timeout)
    except queue.Empty:
        pytest.fail("timed out waiting for a websocket message")


def ws_wait(ws, pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        msg = ws_recv(ws, timeout=max(0.1, deadline - time.monotonic()))
        if pred(msg):
            return msg
    pytest.fail("timed out waiting for the expected websocket message")


def test_websocket_sends_state_on_connect(env):
    ws_meta = new_ws(env, "Live")
    with env.client.websocket_connect(WS_URL) as ws:
        msg = ws_recv(ws)
    assert msg["type"] == "state"
    assert msg["data"] == env.client.get("/api/state").json() | {
        "recording": msg["data"]["recording"],
    }
    assert msg["data"]["workspaces"][0]["id"] == ws_meta["id"]


def test_websocket_pushes_state_after_change(env):
    with env.client.websocket_connect(WS_URL) as ws:
        assert ws_recv(ws)["type"] == "state"
        ws_meta = new_ws(env, "Pushed")
        msg = ws_wait(
            ws, lambda m: m["type"] == "state" and m["data"]["workspaces"]
        )
        assert msg["data"]["workspaces"][0]["id"] == ws_meta["id"]


def test_websocket_receives_transcript_from_index_thread(env):
    ws_meta = new_ws(env)
    with env.client.websocket_connect(WS_URL) as ws:
        assert ws_recv(ws)["type"] == "state"
        t = threading.Thread(
            target=env.indexer.index,
            args=(ws_meta["id"], "Pushed from a worker thread."),
            kwargs={"t": T0, "source": "file:a.wav"},
        )
        t.start()
        t.join()
        msg = ws_wait(ws, lambda m: m["type"] == "transcript")
    assert msg == {
        "type": "transcript",
        "workspaceId": ws_meta["id"],
        "entry": {"text": "Pushed from a worker thread.", "t": T0, "source": "file:a.wav"},
    }


def test_websocket_receives_answer_and_system_events(env):
    new_ws(env)
    with env.client.websocket_connect(WS_URL) as ws:
        assert ws_recv(ws)["type"] == "state"
        qid = env.client.post("/api/questions", json={"text": "q"}).json()["id"]
        ans = ws_wait(ws, lambda m: m["type"] == "answer")
        assert ans["id"] == qid and ans["text"] == "The answer."
        assert set(ans) == {"type", "id", "text", "sources", "scopeNames"}

        env.service._system("info", "hello")
        assert ws_wait(ws, lambda m: m["type"] == "system") == {
            "type": "system", "level": "info", "text": "hello",
        }


def test_websocket_state_pushed_periodically_while_ingesting(env, monkeypatch):
    import assistant.server as server
    ws_meta = new_ws(env)
    _upload(env, ws_meta["id"], "p.mp3")
    env.ingest.progress = 0.5
    with env.client.websocket_connect(WS_URL) as ws:
        assert ws_recv(ws)["data"]["fileProgress"]["progress"] == 0.5
        env.ingest.progress = 0.75
        msg = ws_wait(
            ws,
            lambda m: m["type"] == "state"
            and m["data"]["fileProgress"]
            and m["data"]["fileProgress"]["progress"] == 0.75,
            timeout=3.0,
        )
        assert msg["data"]["fileProgress"]["file"] == "p.mp3"
    assert server.TUI_REFRESH_INTERVAL == 0.5


# ── lifecycle ─────────────────────────────────────────────────────────

def test_startup_does_not_block_the_event_loop(tmp_path):
    gate = threading.Event()
    e = make_env(tmp_path, start_gate=gate)
    with TestClient(e.app, base_url=BASE) as client:
        # the lifespan came up although IndexPipeline.start() is still blocked
        r = client.get("/api/state")
        assert r.status_code == 200
        assert r.json()["workspaces"] == []
        assert r.json()["warnings"][0] == "Starting up: loading models..."
        r = client.post("/api/workspaces", json={"name": "x"})
        assert r.status_code == 503
        with client.websocket_connect(WS_URL) as ws:
            assert ws_recv(ws)["type"] == "state"
            gate.set()
            wait_for(lambda: e.service.ready)
            ws_wait(ws, lambda m: m["type"] == "state" and m["data"]["model"] is not None)
        assert client.post("/api/workspaces", json={"name": "x"}).status_code == 200


def test_start_failure_returns_503_with_reason(tmp_path):
    e = make_env(tmp_path)

    def boom(on_index):
        raise RuntimeError("no gpu")

    e.service._indexer_factory = boom
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.start_error is not None)
        r = client.post("/api/workspaces", json={"name": "x"})
        assert r.status_code == 503 and "no gpu" in r.json()["detail"]
        state = client.get("/api/state")
        assert state.status_code == 200
        assert "no gpu" in state.json()["warnings"][0]


def test_unreadable_metadata_is_not_overwritten_on_shutdown(tmp_path):
    ws_dir = tmp_path / "workspaces"
    ws_dir.mkdir()
    meta = ws_dir / "metadata.json"
    meta.write_text("{ not json", encoding="utf-8")
    e = make_env(tmp_path)
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.start_error is not None)
        assert client.post("/api/workspaces", json={"name": "x"}).status_code == 503
    assert meta.read_text(encoding="utf-8") == "{ not json"


def test_workspaces_loaded_from_disk_on_start(tmp_path):
    ws_dir = tmp_path / "workspaces"
    mgr = WorkspaceManager(ws_dir)
    old = mgr.create("Saved")
    mgr.to_disk()
    e = make_env(tmp_path)
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        state = client.get("/api/state").json()
    assert [w["id"] for w in state["workspaces"]] == [old.id]
    assert state["activeId"] == old.id
    assert state["workspaces"][0]["chunkCount"] == 0


def test_shutdown_stops_audio_and_indexer_and_persists(tmp_path):
    e = make_env(tmp_path)
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        ws = client.post("/api/workspaces", json={"name": "Keep"}).json()
        wait_for(lambda: e.audio.is_recording)
        # simulate a stale file so we can see it is removed
        stale = e.uploads / ("a" * 32)
        stale.mkdir(parents=True, exist_ok=True)
        (stale / "x.mp3").write_bytes(b"x")
        (e.ws_dir / "metadata.json").unlink()  # prove shutdown rewrites it
    assert e.audio.stop_calls >= 1 and not e.audio.is_recording
    assert e.indexers[0].stopped
    data = json.loads((e.ws_dir / "metadata.json").read_text(encoding="utf-8"))
    assert ws["id"] in data["workspaces"]
    assert not stale.exists()


def test_shutdown_cancels_running_question(tmp_path):
    e = make_env(tmp_path)
    e.local.gate.clear()
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        client.post("/api/workspaces", json={"name": "W"})
        client.post("/api/questions", json={"text": "slow"})
        wait_for(lambda: len(e.local.calls) == 1)
    ev = next_event(e.events, "answer_cancelled", timeout=3)
    assert ev["type"] == "answer_cancelled"


# ── static frontend ───────────────────────────────────────────────────

def test_serves_frontend_dist_with_spa_fallback(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    e = make_env(tmp_path)
    e.app = create_app(e.service, port=PORT, frontend_dist=dist)
    with TestClient(e.app, base_url=BASE) as client:
        wait_for(lambda: e.service.ready)
        assert client.get("/").text == "<html>app</html>"
        assert client.get("/assets/app.js").text == "console.log(1)"
        assert client.get("/some/client/route").text == "<html>app</html>"
        assert client.get("/api/state").status_code == 200
        assert client.get("/api/nope").status_code == 404
        assert "secret" not in client.get("/../secret.txt").text
        assert "secret" not in client.get("/%2e%2e/secret.txt").text


def test_no_static_routes_without_dist(env):
    assert env.client.get("/").status_code == 404
