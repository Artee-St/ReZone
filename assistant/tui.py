"""Textual TUI — Claude Code-style single conversation pane with slash commands."""
from __future__ import annotations
import threading
import time
from collections import namedtuple
from pathlib import Path
from typing import Optional

from textual.app import App, ComposeResult
from textual.widgets import Header, Static, RichLog, Input, ListView, ListItem
from textual.reactive import reactive
from textual.binding import Binding

from assistant.config import TUI_REFRESH_INTERVAL, EXPORTS_DIR, ensure_directories
from assistant.workspace import WorkspaceManager
from assistant.commands import parse_command, CommandType, HELP_TEXT
from assistant.indexer import IndexPipeline
from assistant.rag import RAGPipeline
from assistant.model_provider import LocalGGUFProvider, AgnesAPIProvider, ModelProvider, RAGCancelled
from assistant.audio import AudioPipeline
from assistant.file_ingest import FileIngestion

PendingItem = namedtuple("PendingItem", ["text", "ws_ids"])


class ConversationLog(RichLog):
    """Single scrollable conversation feed — transcript, commands, Q&A all flow here."""

    def add_transcript(self, text: str, timestamp: float, source: str) -> None:
        ts = self._fmt_ts(timestamp)
        src_tag = f" [{source}]" if source else ""
        self.write(f"[dim italic]{ts}{src_tag}  {text}[/]")

    def add_user(self, text: str) -> None:
        self.write(f"[bold cyan]▸ You:[/] {text}")

    def add_assistant(self, text: str, sources: list[dict] | None = None,
                      scope_names: list[str] | None = None) -> None:
        header = "[bold green]◂ Assistant[/]"
        if scope_names:
            header += f" [dim][{'+'.join(scope_names)}][/]"
        self.write(header)
        self.write(text)
        if sources:
            self.write("[dim]── Sources ──[/]")
            for src in sources:
                ts = self._fmt_ts(src.get("t", 0))
                snippet = src.get("text", "")[:150]
                ws_name = src.get("workspace", "?")
                self.write(
                    f"[dim green]{ws_name} {ts}[/]  "
                    f"[dim]{snippet}[/]"
                )

    def add_system(self, text: str, is_error: bool = False) -> None:
        if is_error:
            self.write(f"[bold red]✖ {text}[/]")
        else:
            self.write(f"[dim italic]● {text}[/]")

    @staticmethod
    def _fmt_ts(t: float) -> str:
        if t is None or t == 0:
            return "[--:--:--]"
        mins, secs = divmod(int(t), 60)
        hours, mins = divmod(mins, 60)
        return f"[{hours:02d}:{mins:02d}:{secs:02d}]"


class QueueOverlay(ListView):
    """Overlay ListView for browsing pending queue and sent history."""

    BINDINGS = [
        Binding("escape", "close_overlay", "Close"),
        Binding("enter", "select_item", "Select"),
    ]

    def __init__(self, parent_app, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._app = parent_app

    def action_close_overlay(self) -> None:
        self._app._close_queue_overlay()

    def action_select_item(self) -> None:
        if self.index is None:
            return
        total_pending = len(self._app._pending_queue)
        if self.index < total_pending:
            self._app._edit_pending_index = self.index
            self._app.query_one("#input", Input).value = \
                self._app._pending_queue[self.index].text
        else:
            hist_idx = self.index - total_pending
            rev_sent = list(reversed(self._app._sent_history))
            if hist_idx < len(rev_sent):
                self._app.query_one("#input", Input).value = rev_sent[hist_idx]
        self._app._close_queue_overlay()


class StatusLine(Static):
    """Minimal single-line status bar."""

    recording = reactive(False)
    workspace_name = reactive("")
    chunk_count = reactive(0)
    scope_text = reactive("current")
    file_progress = reactive("")
    processing = reactive(False)
    queue_count = reactive(0)
    star_on = reactive(False)
    model_label = reactive("")

    def render(self) -> str:
        if self.processing:
            star = "⭐" if self.star_on else "  "
            rec = f"{star} 思考中..."
        else:
            rec = "\U0001f534" if self.recording else "⏸"
        parts = [f"{rec} {self.workspace_name or 'No workspace'}"]
        if self.model_label:
            parts.append(f"· {self.model_label}")
        if self.queue_count > 0 and self.processing:
            parts.append(f"\U0001f4cb{self.queue_count}")
        if self.chunk_count:
            parts.append(f"· {self.chunk_count} chunks")
        parts.append(f"· scope: {self.scope_text}")
        if self.file_progress:
            parts.append(f"· \U0001f4c1 {self.file_progress}")
        return "  ".join(parts)


class LectureAssistantApp(App):
    """Claude Code-style TUI: one conversation pane, input bar, slash commands."""

    CSS = """
    #conversation {
        height: 1fr;
        border: none;
        padding: 0 1;
    }

    #input {
        dock: bottom;
        margin-top: 1;
        border-top: solid $primary-darken-2;
        padding: 0 1;
    }

    StatusLine {
        dock: bottom;
        height: 1;
        background: $primary-darken-2;
        color: $text-muted;
        padding: 0 1;
    }

    Header {
        dock: top;
    }

    QueueOverlay {
        dock: bottom;
        height: auto;
        max-height: 50%;
        border: solid $accent;
        background: $surface;
        margin: 0 1;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit"),
        Binding("escape", "focus_input", "Focus Input"),
        Binding("up", "show_queue_overlay", "Queue", key_display="↑"),
    ]

    def __init__(self) -> None:
        super().__init__()
        ensure_directories()
        self.ws_manager = WorkspaceManager()
        self.indexer = IndexPipeline(on_index=self._on_chunk_indexed)
        self.indexer.start()
        self.audio: Optional[AudioPipeline] = None
        self.file_ingest = FileIngestion(
            self.indexer.queue, self._get_active_ws_id
        )
        self.rag: Optional[RAGPipeline] = None
        self._providers: dict[str, ModelProvider] = {}
        self._active_provider_name = "local"
        self._scope_ids: list[str] = []
        self._shown_count = 0
        self._startup_warnings: list[str] = []

        self._pending_queue: list[PendingItem] = []
        self._processing: PendingItem | None = None
        self._sent_history: list[str] = []
        self._cancel_event = threading.Event()
        self._worker_thread: threading.Thread | None = None
        self._queue_overlay_visible = False
        self._star_on = False
        self._edit_pending_index: int | None = None

    # ── helpers ────────────────────────────────────────────────────

    def _get_active_ws_id(self) -> Optional[str]:
        ws = self.ws_manager.active_workspace
        return ws.id if ws else None

    def _log(self) -> ConversationLog:
        return self.query_one("#conversation", ConversationLog)

    def _say(self, text: str, is_error: bool = False) -> None:
        self._log().add_system(text, is_error=is_error)

    def _get_scope_ids(self) -> tuple[list[str], dict]:
        """Resolve current scope to (ws_ids, name_map)."""
        if self._scope_ids:
            ws_ids = self._scope_ids
        else:
            active = self.ws_manager.active_workspace
            if not active:
                return [], {}
            ws_ids = [active.id]
        name_map = {
            wid: self.ws_manager.workspaces[wid].name
            for wid in ws_ids if wid in self.ws_manager.workspaces
        }
        ws_ids = [wid for wid in ws_ids if wid in self.ws_manager.workspaces]
        return ws_ids, name_map

    def _do_question(self, text: str, ws_ids: list[str],
                      name_map: dict[str, str],
                      cancel_event: threading.Event) -> None:
        """Run RAG query in a worker thread. Posts results via call_from_thread."""
        try:
            answer = self.rag.ask(text, ws_ids, name_map, cancel_event=cancel_event)
            scope_names = list(name_map.values())
            self.call_from_thread(self._on_answer_complete, answer, scope_names)
        except RAGCancelled:
            self.call_from_thread(self._on_answer_cancelled)
        except Exception as exc:
            self.call_from_thread(self._on_answer_error, exc)

    def _on_answer_complete(self, answer, scope_names: list[str]) -> None:
        """Main-thread callback: display answer and dequeue next."""
        self._log().add_assistant(answer.text, answer.sources, scope_names)
        self._processing = None
        self._worker_thread = None
        self._dequeue_next()

    def _on_answer_cancelled(self) -> None:
        """Main-thread callback: show cancelled message and dequeue next."""
        self._say("✖ Cancelled")
        self._processing = None
        self._worker_thread = None
        self._dequeue_next()

    def _on_answer_error(self, exc: Exception) -> None:
        """Main-thread callback: show error and dequeue next."""
        self._say(f"Query failed: {exc}", is_error=True)
        self._processing = None
        self._worker_thread = None
        self._dequeue_next()

    def _dequeue_next(self) -> None:
        """Launch next pending item if any, otherwise return to idle."""
        while self._pending_queue:
            if self._queue_overlay_visible:
                self._close_queue_overlay()
            item = self._pending_queue.pop(0)
            if self._edit_pending_index is not None:
                if self._edit_pending_index == 0:
                    self._edit_pending_index = None
                else:
                    self._edit_pending_index -= 1
            name_map = {
                wid: self.ws_manager.workspaces[wid].name
                for wid in item.ws_ids if wid in self.ws_manager.workspaces
            }
            ws_ids = [wid for wid in item.ws_ids if wid in self.ws_manager.workspaces]
            if not ws_ids:
                self._say("No valid workspace for queued question — skipped.")
                continue
            self._processing = item
            self._cancel_event.clear()
            self._worker_thread = threading.Thread(
                target=self._do_question,
                args=(item.text, ws_ids, name_map, self._cancel_event),
                daemon=True,
            )
            self._worker_thread.start()
            return
        # Queue empty — back to idle

    def _drain_queue(self) -> None:
        """Shutdown: cancel in-flight work, wait for worker thread."""
        if self._processing is not None:
            self._cancel_event.set()
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=2.0)

    def _show_queue_overlay(self) -> None:
        """Show overlay with pending queue items and sent history."""
        if self._queue_overlay_visible:
            return

        input_widget = self.query_one("#input", Input)
        if input_widget.value.strip():
            return

        items = []
        for i, pending in enumerate(self._pending_queue):
            prefix = "▶ " if i == 0 else "  "
            items.append(ListItem(
                Label(f"⏳ {prefix}{pending.text}"),
                id=f"pending-{i}",
            ))
        for j, sent in enumerate(reversed(self._sent_history)):
            if j >= 10:
                break
            items.append(ListItem(
                Label(f"✓    {sent}"),
                id=f"sent-{j}",
            ))

        if not items:
            return

        overlay = QueueOverlay(self, *items, id="queue-overlay")
        input_widget.display = False
        self.mount(overlay)
        self._queue_overlay_visible = True
        overlay.focus()

    def _close_queue_overlay(self) -> None:
        """Close the queue overlay and restore input."""
        overlay = self.query_one("#queue-overlay", expect_ready=False)
        if overlay is not None:
            overlay.remove()
        input_widget = self.query_one("#input", Input)
        input_widget.display = True
        self._queue_overlay_visible = False
        input_widget.focus()

    def _on_chunk_indexed(self, workspace_id: str, entry: dict) -> None:
        """Callback from IndexPipeline when a chunk hits Chroma."""
        ws = self.ws_manager.workspaces.get(workspace_id)
        if ws:
            src = entry.get("source", "")
            if src == "live":
                ws.source = "both" if ws.source == "file" else "live"
            elif src.startswith("file:"):
                ws.source = "both" if ws.source == "live" else "file"
        self.ws_manager.append_transcript(workspace_id, entry)

    # ── compose ────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield Header()
        yield ConversationLog(id="conversation", markup=True, wrap=True, highlight=True, max_lines=5000)
        yield StatusLine(id="status")
        yield Input(id="input", placeholder="Type message or /command…")

    # ── lifecycle ──────────────────────────────────────────────────

    def on_mount(self) -> None:
        self.ws_manager.from_disk()

        from assistant.config import validate_environment
        self._startup_warnings = validate_environment()

        try:
            self._providers["local"] = LocalGGUFProvider()
            self._providers["api"] = AgnesAPIProvider()
            provider = self._providers["local"]
            if not provider.is_available():
                provider = self._providers["api"]
                self._active_provider_name = "api"
            self.rag = RAGPipeline(self.indexer, provider)
        except Exception:
            pass

        self.audio = AudioPipeline(self.indexer.queue, self._get_active_ws_id)

        if not self.ws_manager.workspaces:
            self._say("Welcome! Create your first workspace with  [bold]/new <name>[/]")
            self._say("Type  [bold]/help[/]  to see all commands.")
        else:
            active = self.ws_manager.active_workspace
            if active:
                self._say(
                    f"Loaded workspace:  [bold]{active.name}[/]  —  "
                    "[bold]/record[/] to start, or ask a question."
                )

        for w in self._startup_warnings:
            self._say(f"⚠ {w}", is_error=True)

        self.set_interval(TUI_REFRESH_INTERVAL, self._tick)
        self.query_one("#input", Input).focus()

    # ── input handling ─────────────────────────────────────────────

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return

        if self._edit_pending_index is not None:
            # Editing a pending queue item — save in-place
            idx = self._edit_pending_index
            if idx >= len(self._pending_queue):
                self._edit_pending_index = None
                return
            old = self._pending_queue[idx]
            self._pending_queue[idx] = PendingItem(text, old.ws_ids)
            self._edit_pending_index = None
            return

        # Normal submit or sent-history re-submit
        if text.startswith("/"):
            self._handle_command(parse_command(text))
        else:
            self._log().add_user(text)
            self._sent_history.append(text)
            if len(self._sent_history) > 50:
                self._sent_history = self._sent_history[-50:]
            self._handle_question(text)

    # ── command dispatch ───────────────────────────────────────────

    def _handle_command(self, cmd) -> None:
        if cmd.type == CommandType.QUESTION:
            self._handle_question(cmd.args)
        elif cmd.type == CommandType.NEW:
            self._handle_new(cmd.args)
        elif cmd.type == CommandType.SWITCH:
            self._handle_switch(cmd.args)
        elif cmd.type == CommandType.STOP:
            self._handle_stop()
        elif cmd.type == CommandType.RECORD:
            self._handle_record()
        elif cmd.type == CommandType.UPLOAD:
            self._handle_upload(cmd.args)
        elif cmd.type == CommandType.SCOPE:
            self._handle_scope(cmd.args)
        elif cmd.type == CommandType.SCOPE_ALL:
            self._handle_scope_all()
        elif cmd.type == CommandType.LIST:
            self._handle_list()
        elif cmd.type == CommandType.DELETE:
            self._handle_delete(cmd.args)
        elif cmd.type == CommandType.RENAME:
            self._handle_rename(cmd.args)
        elif cmd.type == CommandType.EXPORT:
            self._handle_export()
        elif cmd.type == CommandType.HELP:
            self._say(HELP_TEXT)
        elif cmd.type == CommandType.MODEL:
            self._handle_model(cmd.args)
        elif cmd.type == CommandType.ERROR:
            self._say(cmd.args, is_error=True)

    # ── question / RAG ─────────────────────────────────────────────

    def _handle_question(self, question: str) -> None:
        """Enqueue question. Fires immediately if idle, else queues."""
        if not self.rag:
            self._say("No model available — check config.", is_error=True)
            return

        ws_ids, name_map = self._get_scope_ids()
        if not ws_ids:
            self._say("No workspace. Create one with  [bold]/new <name>[/]", is_error=True)
            return

        item = PendingItem(question, ws_ids)

        if self._processing is None:
            self._processing = item
            self._cancel_event.clear()
            self._worker_thread = threading.Thread(
                target=self._do_question,
                args=(question, ws_ids, name_map, self._cancel_event),
                daemon=True,
            )
            self._worker_thread.start()
        else:
            self._pending_queue.append(item)

    # ── slash command handlers ─────────────────────────────────────

    def _handle_new(self, name: str) -> None:
        ws = self.ws_manager.create(name)
        self.indexer.get_or_create_collection(ws.id)
        self._say(f"Created workspace:  [bold]{ws.name}[/]")
        if self.audio and not self.audio.is_recording:
            self.audio.start()
            self._say("Recording started. \U0001f534")

    def _handle_switch(self, name: str) -> None:
        ws = self.ws_manager.get_by_name(name)
        if not ws:
            self._say(f"No workspace named '{name}'. Use  [bold]/list[/]  to see all.", is_error=True)
            return
        old_active = self.ws_manager.active_workspace
        self.ws_manager.switch(ws.id)
        self._shown_count = 0
        if old_active and self.audio and self.audio.is_recording:
            self._say(
                f"Switched to  [bold]{ws.name}[/]  — "
                f"\U0001f534 [bold]{old_active.name}[/]  still recording in background."
            )
        else:
            self._say(f"Switched to  [bold]{ws.name}[/]")

    def _handle_stop(self) -> None:
        if self.audio and self.audio.is_recording:
            self.audio.stop()
            self._say("Recording stopped. ⏸")
        else:
            self._say("Not recording.", is_error=True)

    def _handle_record(self) -> None:
        active = self.ws_manager.active_workspace
        if not active:
            self._say("No workspace. Create one with  [bold]/new <name>[/]", is_error=True)
            return
        if self.audio and self.audio.is_recording:
            self._say("Already recording.", is_error=True)
            return
        if self.audio:
            self.audio.start()
        self._say(f"Recording resumed in  [bold]{active.name}[/]  \U0001f534")

    def _handle_upload(self, filepath: str) -> None:
        active = self.ws_manager.active_workspace
        if not active:
            self._say("No workspace. Create one with  [bold]/new <name>[/]  first.", is_error=True)
            return
        path = Path(filepath)
        if not path.exists():
            self._say(f"File not found: {filepath}", is_error=True)
            return
        try:
            self.file_ingest.ingest(str(path), active.id)
            self._say(f"\U0001f4c1 Ingesting  [bold]{path.name}[/]  into  [bold]{active.name}[/]…")
        except RuntimeError:
            self._say("Ingestion already in progress. Wait for it to finish.", is_error=True)

    def _handle_scope(self, args: str) -> None:
        names = args.split()
        ids = []
        for name in names:
            ws = self.ws_manager.get_by_name(name)
            if ws:
                ids.append(ws.id)
            else:
                self._say(f"No workspace named '{name}'.", is_error=True)
                return
        self._scope_ids = ids
        self._say(f"Scope set to:  [bold]{' + '.join(names)}[/]  ({len(ids)} workspace(s))")

    def _handle_scope_all(self) -> None:
        self._scope_ids = list(self.ws_manager.workspaces.keys())
        self._say(f"Scope set to:  [bold]all[/]  ({len(self._scope_ids)} workspace(s))")

    def _handle_list(self) -> None:
        if not self.ws_manager.workspaces:
            self._say("No workspaces. Create one with  [bold]/new <name>[/]")
            return
        active_id = self.ws_manager.active_id
        lines = ["[bold]Workspaces:[/]"]
        for ws in self.ws_manager.workspaces.values():
            mark = "▶" if ws.id == active_id else " "
            lines.append(
                f"  {mark} [bold]{ws.name}[/] — {ws.chunk_count} chunks, "
                f"source: {ws.source}"
            )
        self._say("\n".join(lines))

    def _handle_delete(self, name: str) -> None:
        ws = self.ws_manager.get_by_name(name)
        if not ws:
            self._say(f"No workspace named '{name}'.", is_error=True)
            return
        if ws.id in self._scope_ids:
            self._scope_ids.remove(ws.id)
        self.indexer.delete_collection(ws.id)
        self.ws_manager.delete(ws.id)
        self._say(f"Deleted workspace:  [bold]{name}[/]")

    def _handle_rename(self, new_name: str) -> None:
        active = self.ws_manager.active_workspace
        if not active:
            self._say("No active workspace.", is_error=True)
            return
        old_name = active.name
        try:
            self.ws_manager.rename(active.id, new_name)
            self._say(f"Renamed  [bold]{old_name}[/]  →  [bold]{new_name}[/]")
        except ValueError as e:
            self._say(str(e), is_error=True)

    def _handle_export(self) -> None:
        active = self.ws_manager.active_workspace
        if not active:
            self._say("No active workspace to export.", is_error=True)
            return
        log = self.ws_manager.get_transcript_log(active.id)
        if not log:
            self._say("No transcript to export.", is_error=True)
            return
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        safe_name = "".join(c for c in active.name if c.isalnum() or c in " -_").strip()
        filepath = EXPORTS_DIR / f"{safe_name}.md"
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"# {active.name}\n\n")
            f.write(f"Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n")
            for entry in log:
                t = entry.get("t", 0)
                mins, secs = divmod(int(t), 60)
                hours, mins = divmod(mins, 60)
                f.write(f"**[{hours:02d}:{mins:02d}:{secs:02d}]** {entry['text']}\n\n")
        self._say(f"Exported transcript to:  [bold]{filepath}[/]")

    def _handle_model(self, name: str) -> None:
        """Switch the active model provider."""
        name = name.lower().strip()
        if name not in self._providers:
            available = ", ".join(self._providers.keys())
            self._say(
                f"Unknown model '{name}'. Available: {available}",
                is_error=True,
            )
            return
        provider = self._providers[name]
        if not provider.is_available():
            if name == "api":
                self._say(
                    "Agnes API not configured. Set AGNES_API_KEY in your environment.",
                    is_error=True,
                )
            else:
                self._say(
                    "Local model not found. Place a GGUF file in models/.",
                    is_error=True,
                )
            return
        self._active_provider_name = name
        self.rag.provider = provider
        self._say(f"Model switched to:  [bold]{provider.label}[/]")

    # ── tick ───────────────────────────────────────────────────────

    def _tick(self) -> None:
        """Periodic refresh: status bar + transcript polling."""
        status = self.query_one(StatusLine)
        active = self.ws_manager.active_workspace
        status.recording = bool(self.audio and self.audio.is_recording)
        status.workspace_name = active.name if active else ""
        status.chunk_count = active.chunk_count if active else 0
        if self._scope_ids:
            names = [
                self.ws_manager.workspaces[wid].name
                for wid in self._scope_ids if wid in self.ws_manager.workspaces
            ]
            status.scope_text = "+".join(names) if names else "all"
        else:
            status.scope_text = "current"
        if self.file_ingest.is_running:
            pct = int(self.file_ingest.progress * 100)
            status.file_progress = f"{self.file_ingest.current_file} {pct}%"
        else:
            status.file_progress = ""
        status.processing = self._processing is not None
        status.queue_count = len(self._pending_queue)
        if self.rag and self.rag.provider:
            status.model_label = self.rag.provider.label
        self._star_on = not self._star_on
        status.star_on = self._star_on
        self._poll_transcript()

    def _poll_transcript(self) -> None:
        active = self.ws_manager.active_workspace
        if not active:
            return
        log = self.ws_manager.get_transcript_log(active.id)
        if not log:
            return
        log_view = self._log()
        new_entries = log[self._shown_count:]
        for entry in new_entries:
            log_view.add_transcript(entry["text"], entry.get("t"), entry.get("source", ""))
        self._shown_count = len(log)

    # ── actions ────────────────────────────────────────────────────

    def action_focus_input(self) -> None:
        # If overlay is open, close it
        if self._queue_overlay_visible:
            self._close_queue_overlay()
            return

        input_widget = self.query_one("#input", Input)
        # Cancel processing if ESC pressed while idle input is focused and processing
        if (self._processing is not None
                and input_widget.has_focus
                and not input_widget.value.strip()):
            self._cancel_event.set()
            return

        input_widget.focus()

    def action_show_queue_overlay(self) -> None:
        """Show queue overlay when Up pressed on empty input."""
        input_widget = self.query_one("#input", Input)
        if not input_widget.has_focus:
            return
        if input_widget.value.strip():
            return
        self._show_queue_overlay()

    def action_quit(self) -> None:
        """Clean shutdown: drain queue, stop audio, stop indexer, persist workspaces."""
        self._drain_queue()
        if self.audio:
            self.audio.stop()
        self.indexer.stop()
        self.ws_manager.to_disk()
        self.exit()
