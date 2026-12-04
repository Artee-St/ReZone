# ReZone : Live Lecture / Meeting Assistant

Real-time RAG assistant with workspace management, streaming ASR, incremental vector indexing, and local LLM Q&A. It has two interfaces: a Textual TUI, and a local web app with a three-column layout.

## Features

- **🎙️ Live transcription**: mic capture with VAD → faster-whisper ASR, streams transcript in real time
- **📁 File ingestion**: upload pre-recorded audio (mp3, wav, m4a, ogg, flac, opus) into any workspace
- **🗂️ Workspaces**: isolate each lecture/meeting with its own transcript, vector store, and metadata
- **🔍 Multi-workspace RAG**: ask questions against one, several, or all workspaces at once
- **💬 Chat with sources**: answers cite the workspace and timestamp of each source
- **📝 Export**: save transcripts to markdown files
- **🔄 Model switching**: toggle between the local GGUF model and the Agnes cloud API
- **⚙️ Model settings in the web app**: enter the API endpoint, model and key in the app, re-check the connection, and see why a model is unavailable
- **⏳ Question queue**: stack multiple questions while one is processing
- **✖ Cancel generation**: cancel an in-progress answer
- **🏠 Local by default**: no API key is needed for the local model. The cloud API is optional.

## Requirements

- **Python** 3.10+
- **GPU** recommended (NVIDIA with CUDA). Tested on RTX 4090D 24GB.
- **GGUF model**: place a compatible model in `models/`, for example `Qwen3-8B-Q4_K_M.gguf`. The file name is set by `LLM_MODEL_FILE` in `assistant/config.py`.
- **Cloud API (optional)**: set the `AGNES_API_KEY` environment variable, or save the key in the web app's API settings. The key is stored in `settings.json` in the project root, which is git-ignored.
- **Node.js** 18+ and npm, only for building or developing the web frontend

## Quick Start

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Download a GGUF model and place it in models/
#    Example: models/Qwen3-8B-Q4_K_M.gguf

# 3a. Launch the terminal UI
py -m assistant

# 3b. Or launch the web app (http://127.0.0.1:8765)
py -m assistant --web
```

### Terminal UI: batch ingest at startup

```bash
py -m assistant --files lecture1.mp3 meeting.wav --workspace "CS 301"
```

`--files` and `--workspace` only work with the TUI. The web app has an upload button instead.

### Web app: build and develop the frontend

The backend serves `frontend/dist` at `/` when that folder exists. Build it once, then run `--web`:

```bash
cd frontend
npm install
npm run build          # type-check, then write frontend/dist
cd ..
py -m assistant --web  # serves the built app at http://127.0.0.1:8765
```

For frontend development, run the backend and the Vite dev server in two terminals:

```bash
py -m assistant --web          # backend on 127.0.0.1:8765
cd frontend && npm run dev     # Vite on http://localhost:5173, proxies /api and /ws
```

Without a backend, open the UI in mock mode with demo data: `npm run dev:mock`, or add `?mock=1` to the page URL.

Add `?squircle=fallback` to the page URL to test the clip-path corner fallback that is used in browsers without `corner-shape` support.

The web server accepts requests only from `localhost` and `127.0.0.1`. Other origins and host names are refused.

## Usage

### Terminal UI: slash commands

| Command | Action |
|---------|--------|
| `/new <name>` | Create a workspace and start recording |
| `/switch <name>` | Switch to another workspace |
| `/stop` / `/record` | Stop or resume recording |
| `/upload <file>` | Ingest an audio file into the current workspace |
| `/scope <name>` | Query from specific workspace(s), or use `*` for all |
| `/list` | List all workspaces with metadata |
| `/delete <name>` | Delete a workspace |
| `/rename <name>` | Rename the current workspace |
| `/export` | Export current transcript to `exports/<name>.md` |
| `/model <name>` | Switch model backend (`local` or `api`) |
| `/help` | Show all commands |

### Terminal UI: keyboard shortcuts

| Key | Action |
|-----|--------|
| `Ctrl+Q` | Quit |
| `↑` (empty input) | Browse pending queue & sent history |
| `Enter` (in queue) | Edit or re-send selected item |
| `Esc` | Close queue overlay; if idle → cancel current Q&A; focus input |

Type any question in the chat bar (without `/`) to query the current scope.

### Terminal UI: typical workflow

```
/new "CS 301 Week 3"        → creates workspace, starts recording
      ... lecture happens, transcript scrolls live ...

/stop                        → pause recording

/upload guest_lecture.mp3    → ingest a file (progress shown in status bar)

/scope "CS 301 Week 3" *     → query this workspace + all others
what is backpropagation?     → RAG answer with cited sources

/export                      → save transcript to exports/CS 301 Week 3.md
```

### Web app

The web app has three columns: workspaces on the left, the conversation in the middle, and the live transcript on the right. Workspaces can be created, renamed, activated and deleted. The scope control chooses which workspaces a question searches.

The header shows the active model and its status. Open the model menu to switch between local and cloud, press Re-check to test the models again, or open the API settings to enter the endpoint, model and key. When the active model is unavailable, the composer shows the reason and send is disabled.

## Architecture

```
Audio Thread (mic callback + VAD)
    → ASR Thread (faster-whisper)
    → Index Queue [(workspace_id, source, text)]
    → Index Thread (chunk → embed → Chroma per-workspace)

Interfaces (both use the same core)
    TUI (Textual)   → assistant/tui.py     → wiring in LectureAssistantApp
    Web app         → assistant/server.py  → REST + WebSocket → assistant/service.py

RAG Pipeline (embed q → Chroma.query(N collections) → merge → LLM)
    → Transcript Panel, Chat Panel, Sidebar, Status Bar (TUI)
    → Workspaces, Conversation, Live Transcript (web)
```

| Module | Purpose |
|--------|---------|
| `assistant/config.py` | Paths, constants, environment validation |
| `assistant/workspace.py` | Workspace CRUD, persistence, thread-safe access |
| `assistant/commands.py` | Slash command parser and dispatch (TUI) |
| `assistant/indexer.py` | Embedding, Chroma, chunking, background indexing thread |
| `assistant/rag.py` | Multi-collection RAG, score normalization, prompt building |
| `assistant/audio.py` | Mic capture (VAD callback), ASR thread, ring buffer |
| `assistant/file_ingest.py` | Audio file transcription worker with progress reporting |
| `assistant/model_provider.py` | Streaming model backends: local GGUF and Agnes cloud API |
| `assistant/settings.py` | Saved API settings (`settings.json`), key handling, validation |
| `assistant/service.py` | UI-agnostic service: the wiring shared by the web app, with model status and connection tests |
| `assistant/server.py` | FastAPI app: REST endpoints, WebSocket events, origin checks, static frontend |
| `assistant/tui.py` | Textual TUI: conversation pane, queue overlay, status bar, command handling |
| `frontend/` | React + TypeScript + Vite web app (`src/api`, `src/state`, `src/components`) |
| `docs/api-contract.md` | REST and WebSocket contract between the server and the web app |

## Project Structure

```
ReZone/
├── assistant/           # Python application source
├── docs/                # API contract
├── frontend/            # Web app (React + Vite)
├── tests/               # Pytest test suite
├── models/              # GGUF model files (git-ignored)
├── workspaces/          # Persisted workspace state (Chroma + metadata, git-ignored)
├── exports/             # Transcript exports (git-ignored)
├── uploads/             # Temporary web uploads (git-ignored)
├── settings.json        # Saved API settings, created by the web app (git-ignored)
├── requirements.txt
├── README.md
└── CLAUDE.md
```

## Running Tests

```bash
# Python tests (about 320, no models, microphone or GPU needed)
py -m pytest tests/ -v

# Single file
py -m pytest tests/test_workspace.py -v

# Single test
py -m pytest tests/test_commands.py::test_parse_new -v
```

The frontend has a type check and a production build, which is the current automated check:

```bash
cd frontend
npm run build
```
