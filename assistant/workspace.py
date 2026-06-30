"""Workspace model and manager -- CRUD, persistence, thread-safe access."""
from __future__ import annotations
import json
import time
import uuid
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


# Note: uses WORKSPACES_DIR from config, but builds its own metadata file path
# when a custom workspaces_dir is provided.


@dataclass
class Workspace:
    """A single lecture/meeting context with its own transcript and vector store."""
    id: str
    name: str
    created_at: float
    source: str = "none"              # "none" | "live" | "file" | "both"
    chroma_collection: str = ""       # set to f"ws_{id}" after init
    transcript_log: list[dict] = field(default_factory=list)
    chunk_count: int = 0

    def __post_init__(self) -> None:
        if not self.chroma_collection:
            self.chroma_collection = f"ws_{self.id}"


class WorkspaceManager:
    """Manages workspace lifecycle, persistence, and thread-safe access."""

    def __init__(self, workspaces_dir: Optional[Path] = None) -> None:
        from assistant.config import WORKSPACES_DIR
        self._workspaces_dir = workspaces_dir or WORKSPACES_DIR
        self._metadata_file = self._workspaces_dir / "metadata.json"
        self._lock = threading.Lock()
        self._active_id: Optional[str] = None
        self.workspaces: dict[str, Workspace] = {}

    @property
    def active_id(self) -> Optional[str]:
        with self._lock:
            return self._active_id

    @active_id.setter
    def active_id(self, value: str) -> None:
        with self._lock:
            self._active_id = value

    @property
    def active_workspace(self) -> Optional[Workspace]:
        aid = self.active_id
        return self.workspaces.get(aid) if aid else None

    def create(self, name: str) -> Workspace:
        """Create a new workspace with a unique name. Returns the workspace."""
        ws_id = str(uuid.uuid4()).replace("-", "")
        # Ensure unique user-facing name
        existing_names = {ws.name for ws in self.workspaces.values()}
        final_name = name
        if final_name in existing_names:
            suffix = 2
            while f"{name} ({suffix})" in existing_names:
                suffix += 1
            final_name = f"{name} ({suffix})"

        ws = Workspace(
            id=ws_id,
            name=final_name,
            created_at=time.time(),
        )
        with self._lock:
            self.workspaces[ws_id] = ws
            self._active_id = ws_id
        return ws

    def switch(self, ws_id: str) -> None:
        """Switch active workspace. Raises KeyError if not found."""
        with self._lock:
            if ws_id not in self.workspaces:
                raise KeyError(f"Workspace not found: {ws_id}")
            self._active_id = ws_id

    def delete(self, ws_id: str) -> None:
        """Delete workspace. Raises KeyError if not found."""
        with self._lock:
            if ws_id not in self.workspaces:
                raise KeyError(f"Workspace not found: {ws_id}")
            del self.workspaces[ws_id]
            if self._active_id == ws_id:
                self._active_id = next(iter(self.workspaces)) if self.workspaces else None

    def rename(self, ws_id: str, new_name: str) -> None:
        """Rename a workspace. Raises ValueError if name is taken by another workspace."""
        with self._lock:
            if ws_id not in self.workspaces:
                raise KeyError(f"Workspace not found: {ws_id}")
            # Check for duplicate name
            for other_id, other_ws in self.workspaces.items():
                if other_id != ws_id and other_ws.name == new_name:
                    raise ValueError(f"Workspace named '{new_name}' already exists")
            self.workspaces[ws_id].name = new_name

    def get_by_name(self, name: str) -> Optional[Workspace]:
        """Find workspace by exact name match. Returns None if not found."""
        with self._lock:
            for ws in self.workspaces.values():
                if ws.name == name:
                    return ws
        return None

    def list_names(self) -> list[str]:
        """Return sorted list of workspace names."""
        with self._lock:
            return sorted(ws.name for ws in self.workspaces.values())

    def append_transcript(self, ws_id: str, entry: dict) -> None:
        """Append a transcript entry to a workspace and increment chunk_count."""
        with self._lock:
            if ws_id not in self.workspaces:
                return  # workspace deleted between recording and indexing
            self.workspaces[ws_id].transcript_log.append(entry)
            self.workspaces[ws_id].chunk_count = len(self.workspaces[ws_id].transcript_log)

    def get_transcript_log(self, ws_id: str) -> list[dict]:
        """Get a snapshot of the transcript log for a workspace."""
        with self._lock:
            ws = self.workspaces.get(ws_id)
            return list(ws.transcript_log) if ws else []

    def to_disk(self) -> None:
        """Persist workspace metadata to JSON. Chroma collections persist separately."""
        self._workspaces_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            data = {
                "workspaces": {
                    ws.id: {
                        "name": ws.name,
                        "created_at": ws.created_at,
                        "source": ws.source,
                        "chroma_collection": ws.chroma_collection,
                        "chunk_count": ws.chunk_count,
                    }
                    for ws in self.workspaces.values()
                },
                "last_active": self._active_id,
            }
            with open(self._metadata_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)

    def from_disk(self) -> None:
        """Load workspace metadata from JSON. Chroma collections loaded separately."""
        if not self._metadata_file.exists():
            return
        with open(self._metadata_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        with self._lock:
            self.workspaces.clear()
            for ws_id, ws_data in data.get("workspaces", {}).items():
                self.workspaces[ws_id] = Workspace(
                    id=ws_id,
                    name=ws_data["name"],
                    created_at=ws_data["created_at"],
                    source=ws_data.get("source", "none"),
                    chroma_collection=ws_data.get("chroma_collection", f"ws_{ws_id}"),
                    # chunk_count reset to 0 on reload — transcript_log is session-only.
                    # Chroma is the source of truth for indexed data.
                    chunk_count=0,
                )
            self._active_id = data.get("last_active")
