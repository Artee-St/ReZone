"""Tests for WorkspaceManager CRUD and persistence."""
import json
import tempfile
from pathlib import Path
import pytest
from assistant.workspace import Workspace, WorkspaceManager


@pytest.fixture
def tmp_workspaces_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def manager(tmp_workspaces_dir):
    return WorkspaceManager(workspaces_dir=tmp_workspaces_dir)


def test_create_workspace(manager):
    ws = manager.create("CS 301 Week 3")
    assert ws.name == "CS 301 Week 3"
    assert ws.id is not None
    assert len(ws.id) == 32  # uuid4 without dashes
    assert ws.source == "none"
    assert ws.chunk_count == 0
    assert ws.id in manager.workspaces


def test_create_duplicate_name_suffix(manager):
    ws1 = manager.create("CS 301")
    ws2 = manager.create("CS 301")
    assert ws1.name != ws2.name
    assert "CS 301" in ws2.name


def test_switch_active(manager):
    ws1 = manager.create("Math")
    ws2 = manager.create("Physics")
    manager.switch(ws2.id)
    assert manager.active_id == ws2.id
    manager.switch(ws1.id)
    assert manager.active_id == ws1.id


def test_delete_workspace(manager):
    ws = manager.create("Temp")
    ws_id = ws.id
    manager.delete(ws_id)
    assert ws_id not in manager.workspaces


def test_delete_nonexistent_raises(manager):
    with pytest.raises(KeyError):
        manager.delete("nonexistent-id")


def test_rename_workspace(manager):
    ws = manager.create("Old Name")
    manager.rename(ws.id, "New Name")
    assert manager.workspaces[ws.id].name == "New Name"


def test_rename_collision_raises(manager):
    manager.create("Existing")
    ws2 = manager.create("Other")
    import pytest
    with pytest.raises(ValueError, match="already exists"):
        manager.rename(ws2.id, "Existing")


def test_get_by_name(manager):
    manager.create("CS 301")
    ws = manager.get_by_name("CS 301")
    assert ws is not None
    assert ws.name == "CS 301"
    assert manager.get_by_name("nonexistent") is None


def test_list_names(manager):
    manager.create("CS 301")
    manager.create("Math 201")
    names = manager.list_names()
    assert "CS 301" in names
    assert "Math 201" in names


def test_append_transcript(manager):
    ws = manager.create("CS 301")
    entry = {"text": "Hello world", "t": 1000.0, "source": "live"}
    manager.append_transcript(ws.id, entry)
    assert len(manager.workspaces[ws.id].transcript_log) == 1
    assert manager.workspaces[ws.id].transcript_log[0]["text"] == "Hello world"
    assert manager.workspaces[ws.id].chunk_count == 1


def test_persistence_roundtrip(tmp_workspaces_dir):
    mgr1 = WorkspaceManager(workspaces_dir=tmp_workspaces_dir)
    ws = mgr1.create("CS 301")
    mgr1.append_transcript(ws.id, {"text": "test", "t": 1.0, "source": "live"})
    mgr1.to_disk()

    mgr2 = WorkspaceManager(workspaces_dir=tmp_workspaces_dir)
    mgr2.from_disk()
    assert len(mgr2.workspaces) == 1
    restored = list(mgr2.workspaces.values())[0]
    assert restored.name == "CS 301"
    assert restored.chunk_count == 0  # transcript_log is session-only, reset on reload


def test_from_disk_empty(tmp_workspaces_dir):
    mgr = WorkspaceManager(workspaces_dir=tmp_workspaces_dir)
    mgr.from_disk()  # should not raise
    assert len(mgr.workspaces) == 0
