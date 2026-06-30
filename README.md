# ReZone:Live Lecture / Meeting Assistant

Real-time RAG assistant with workspace management, streaming ASR, incremental vector indexing, and local LLM Q&A — all in a Textual TUI.

## Features

- **🎙️ Live transcription** — mic capture with VAD → faster-whisper ASR, streams transcript in real time
- **📁 File ingestion** — upload pre-recorded audio (mp3, wav, m4a, ogg) into any workspace
- **🗂️ Workspaces** — isolate each lecture/meeting with its own transcript, vector store, and metadata
- **🔍 Multi-workspace RAG** — ask questions against one, several, or all workspaces at once
- **💬 Chat with sources** — answers cite the workspace and timestamp of each source
- **📝 Export** — save transcripts to markdown files
- **🔄 Model switching** — toggle between local GGUF and Agnes cloud API via `/model`
- **⏳ Question queue** — stack multiple questions while one is processing; arrow-up to browse/edit pending items and sent history
- **✖ Cancel generation** — ESC while idle to cancel in-progress Q&A
- **🏠 Fully local** — no API keys, no cloud, runs entirely on your hardware (cloud API optional)

## Requirements

- **Python** 3.10+
- **GPU** recommended (NVIDIA with CUDA) — tested on RTX 4090D 24GB
- **GGUF model** — place a compatible model in `models/` (e.g., `qwen2.5-7b-instruct-q4_K_M.gguf`)
- **Cloud API (optional)** — set `AGNES_API_KEY` env var for Agnes AI cloud fallback when no local model is available

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Download a GGUF model and place it in models/
#    Example: models/qwen2.5-7b-instruct-q4_K_M.gguf

# 3. Launch the TUI
py -m assistant

# 4. Batch ingest files at startup
py -m assistant --files lecture1.mp3 meeting.wav --workspace "CS 301"
```

## Usage

### Slash Commands

| Command | Action |
|---------|--------|
| `/new <name>` | Create a workspace and start recording |
| `/switch <name>` | Switch to another workspace |
| `/stop` / `/record` | Stop or resume recording |
| `/upload <file>` | Ingest an audio file into the current workspace |
| `/scope <name>` | Query from specific workspace(s) — use `*` for all |
| `/list` | List all workspaces with metadata |
| `/delete <name>` | Delete a workspace |
| `/rename <name>` | Rename the current workspace |
| `/export` | Export current transcript to `exports/<name>.md` |
| `/model <name>` | Switch model backend (`local` or `api`) |
| `/help` | Show all commands |

### Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Ctrl+Q` | Quit |
| `↑` (empty input) | Browse pending queue & sent history |
| `Enter` (in queue) | Edit or re-send selected item |
| `Esc` | Close queue overlay; if idle → cancel current Q&A; focus input |

Type any question in the chat bar (without `/`) to query the current scope.

### Typical Workflow

```
/new "CS 301 Week 3"        → creates workspace, starts recording
      ... lecture happens, transcript scrolls live ...

/stop                        → pause recording

/upload guest_lecture.mp3    → ingest a file (progress shown in status bar)

/scope "CS 301 Week 3" *     → query this workspace + all others
what is backpropagation?     → RAG answer with cited sources

/export                      → save transcript to exports/CS 301 Week 3.md
```

## Architecture

```
Audio Thread (mic callback + VAD)
    → ASR Thread (faster-whisper)
    → Index Queue [(workspace_id, source, text)]
    → Index Thread (chunk → embed → Chroma per-workspace)

TUI (Textual async main loop)
    → RAG Pipeline (embed q → Chroma.query(N collections) → merge → llama.cpp)
    → Transcript Panel, Chat Panel, Sidebar, Status Bar
```

| Module | Purpose |
|--------|---------|
| `assistant/config.py` | Paths, constants, environment validation |
| `assistant/workspace.py` | Workspace CRUD, persistence, thread-safe access |
| `assistant/commands.py` | Slash command parser and dispatch |
| `assistant/indexer.py` | Embedding, Chroma, chunking, background indexing thread |
| `assistant/rag.py` | Multi-collection RAG, score normalization, llama.cpp generation |
| `assistant/audio.py` | Mic capture (VAD callback), ASR thread, ring buffer |
| `assistant/file_ingest.py` | Audio file transcription worker with progress reporting |
| `assistant/model_provider.py` | Abstract streaming model backend: local GGUF and Agnes cloud API |
| `assistant/tui.py` | Textual TUI — conversation pane, queue overlay, status bar, command handling |

## Project Structure

```
coursework/
├── assistant/           # Application source
├── tests/               # Pytest test suite (41 tests)
├── models/              # GGUF model files (gitignored)
├── workspaces/          # Persisted workspace state (Chroma + metadata)
├── exports/             # Transcript exports
├── requirements.txt
├── README.md
└── CLAUDE.md
```

## Running Tests

```bash
# All tests
py -m pytest tests/ -v

# Single file
py -m pytest tests/test_workspace.py -v

# Single test
py -m pytest tests/test_commands.py::test_parse_new -v
```

## Design

Full design spec at `docs/superpowers/specs/2026-06-15-lecture-assistant-design.md`.

Implementation plan at `docs/superpowers/plans/2026-06-15-lecture-assistant-plan.md`.
