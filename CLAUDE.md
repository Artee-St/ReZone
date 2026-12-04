# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

ReZone is a live lecture/meeting assistant: mic or audio-file input is transcribed (faster-whisper), indexed per workspace into Chroma, and queried through a RAG pipeline against a local GGUF model (llama.cpp) or the Agnes cloud API. There are two UIs. The original Textual TUI (`assistant/tui.py`) is still the default. A local web app is being built to replace it: a FastAPI backend (`assistant/server.py`, `assistant/service.py`) plus a React frontend in `frontend/`. The web UI has three columns: workspaces on the left, conversation in the middle, live transcript on the right. The visual target is a recent-iOS look with continuous-curvature (squircle) corners. Further UI details will come from the owner.

Developed on Windows (`py` launcher, CUDA DLL path handling in `config.py`).

## Commands

```bash
pip install -r requirements.txt
py -m assistant                                          # launch the TUI
py -m assistant --files a.mp3 b.wav --workspace "CS 301" # ingest files at startup

py -m pytest tests/ -v
py -m pytest tests/test_workspace.py -v
py -m pytest tests/test_commands.py::test_parse_new -v   # single test

# Web UI
py -m assistant --web [--port N]    # same as: py -m assistant.server; serves on 127.0.0.1:8765
cd frontend && npm install
npm run dev                         # Vite on :5173, proxies /api and /ws to :8765
npm run dev:mock                    # no backend needed; or open http://localhost:5173/?mock=1
npm run build                       # tsc --noEmit, then vite build -> frontend/dist
```

When `frontend/dist/index.html` exists, the backend serves it at `/`. `--web` cannot be combined with `--files` or `--workspace`. The Vite dev port is fixed (`--strictPort`), so a stale dev server on 5173 blocks `npm run dev`. Add `?squircle=fallback` to the page URL to force the clip-path squircle fallback.

There is no Python linter configured. A GGUF model must be placed in `models/` (path set by `LLM_MODEL_FILE` in `config.py`, currently `Qwen3-8B-Q4_K_M.gguf`, which differs from the README example). `models/`, `workspaces/` and `exports/` are gitignored runtime directories.

## Architecture

Everything except `tui.py` is UI-independent and can be reused by a new frontend. `tui.py` (`LectureAssistantApp`) is the only orchestration layer. It owns the `WorkspaceManager`, `IndexPipeline`, `AudioPipeline`, `FileIngestion`, `RAGPipeline`, the providers, the scope, and the question queue. A new frontend needs to take over this wiring (or move it into a UI-agnostic service first).

### Web layer

The web API contract is `docs/api-contract.md`. Change the contract file first, then both sides.

- `assistant/service.py` (`ReZoneService`) is a UI-agnostic copy of the wiring `LectureAssistantApp` does. It owns the managers, pipelines, providers, scope and question queue, and reports changes through listener callbacks that are safe to call from worker threads. `tui.py` does not use it, so a behaviour change in one needs a matching change in the other.
- `assistant/server.py` maps the service onto REST and one `/ws` WebSocket. A `Hub` bridges worker-thread events to the asyncio loop and coalesces `state` pushes (50 ms). A middleware rejects any request whose `Origin` or `Host` is not localhost or 127.0.0.1, so other web pages cannot drive the mic.
- Startup loads models in the background. Until it finishes, every endpoint except `GET /api/state` returns 503.
- `service.py` treats the API provider as available only when `AGNES_API_KEY` is a real value (not empty and not the `"yourkey"` placeholder), unlike the TUI path.
- The server stores no chat history. The frontend keeps it per workspace in `localStorage`.
- Uploads are saved under `uploads/<random>/<sanitized name>` and deleted after ingestion.

Frontend (`frontend/src`): `api/` holds one `Api` interface with a real client (`http.ts`) and an in-browser mock (`mock.ts`), selected by `?mock=1` or `VITE_MOCK=1`. `state/store.tsx` is the React context. `squircle/` uses `corner-shape: squircle` when `CSS.supports` reports it, and otherwise a `ResizeObserver`-generated `clip-path` with separate shadow and stroke layers. Styles are plain CSS with custom properties, no UI kit.

### Ingest path (all on background threads)

```
sounddevice callback (silero-vad, must not block) -> RingBuffer
  -> asr-thread (faster-whisper) -> IndexMessage -> IndexPipeline.queue
FileIngestion worker (librosa + VAD split + whisper) -> same queue
  -> index-thread: chunk_text -> embed (bge-small) -> Chroma collection "ws_<id>"
  -> on_index callback -> WorkspaceManager.append_transcript
```

The TUI does not receive transcript pushes. `_tick` runs every `TUI_REFRESH_INTERVAL` (0.5 s) and `_poll_transcript` renders `transcript_log[_shown_count:]` for the active workspace. Any new frontend either polls the same way or needs a real event hook on `on_index`.

### Query path

`RAGPipeline.ask` queries each workspace's Chroma collection, min-max normalizes scores per collection, merges to the top `RETRIEVAL_MERGED_TOP_K`, and fills `PROMPT_TEMPLATE`. It then collects the full generation into one string. The UI gets no token streaming, even though providers yield tokens. `AgnesAPIProvider._split_prompt` depends on the literal `[Role]` and `[Task]` markers in that template, so keep them if you edit the prompt.

In the TUI, each question runs on its own daemon thread and reports back with `call_from_thread`. Questions asked while one is running go to `_pending_queue` (`PendingItem(text, ws_ids)`) and are dequeued in the `_on_answer_*` callbacks. Cancellation is a shared `threading.Event` that providers check between tokens.

### State and persistence

- `WorkspaceManager` (lock-protected) persists only metadata to `workspaces/metadata.json`. `transcript_log` is in memory only, and `from_disk` resets `chunk_count` to 0. After a restart, old workspaces show an empty transcript and `/export` only covers the current session. Chroma is the source of truth for indexed text.
- Chroma collection name is always `ws_<workspace id>`. Workspace names are the user-facing key for commands (`get_by_name`), and `create` auto-suffixes duplicates as `name (2)`.
- `commands.parse_command` turns slash input into `Command(type, args)`. The handlers live in `LectureAssistantApp._handle_*`. New commands need an entry in `COMMAND_MAP`, `CommandType`, `HELP_TEXT`, and `_handle_command`.

## Gotchas

- `tui.py` uses `Label` (queue overlay, ~lines 317 and 324) but never imports it. Opening the overlay with ↑ raises `NameError`.
- Recording follows the active workspace at the moment a transcription finishes (`get_active_ws_id` is called in `_asr_loop`). After `/switch` while recording, new text goes to the new workspace, although the `/switch` message claims the old one "still recording in background".
- `AGNES_API_KEY` defaults to the placeholder `"yourkey"`, so `AgnesAPIProvider.is_available()` is always true. `on_mount` falls back to the API provider whenever the local model file is missing, even with no real key.
- `IndexPipeline.start()` loads the embedding model and is called in `LectureAssistantApp.__init__`. Constructing the app is slow and needs the model cached. `indexer.py` imports `chromadb` and `sentence_transformers` at module level.
- ASR is hard-wired to English (`small.en`, `language="en"`) and `WHISPER_DEVICE` defaults to `"cpu"`.
- `tests/test_tui_queue.py` re-implements the queue logic inline and never imports `tui.py`, so TUI bugs like the missing import are not covered by the tests. `TUI_SIDEBAR_WIDTH` in `config.py` is unused.
