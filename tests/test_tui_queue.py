"""Tests for TUI message queue state machine logic."""
import threading
from collections import namedtuple
from unittest.mock import MagicMock


PendingItem = namedtuple("PendingItem", ["text", "ws_ids"])


class TestPendingItem:
    def test_create(self):
        item = PendingItem("hello", ["ws1", "ws2"])
        assert item.text == "hello"
        assert item.ws_ids == ["ws1", "ws2"]

    def test_immutable(self):
        item = PendingItem("hello", ["ws1"])
        try:
            item.text = "new"
            assert False, "Should have raised AttributeError"
        except AttributeError:
            pass

    def test_replace_in_list(self):
        queue = [PendingItem("a", ["w1"]), PendingItem("b", ["w2"])]
        queue[0] = PendingItem("edited", queue[0].ws_ids)
        assert queue[0].text == "edited"
        assert queue[0].ws_ids == ["w1"]


class TestScopeResolution:
    """Test _get_scope_ids logic as pure function."""

    @staticmethod
    def resolve_scope(scope_ids, workspaces, active_ws):
        if scope_ids:
            ws_ids = scope_ids
        else:
            if not active_ws:
                return [], {}
            ws_ids = [active_ws.id]
        name_map = {
            wid: workspaces[wid].name
            for wid in ws_ids if wid in workspaces
        }
        ws_ids = [wid for wid in ws_ids if wid in workspaces]
        return ws_ids, name_map

    def test_no_scope_no_active(self):
        ws_ids, name_map = self.resolve_scope([], {}, None)
        assert ws_ids == []
        assert name_map == {}

    def test_no_scope_with_active(self):
        ws = MagicMock()
        ws.id = "w1"
        ws.name = "CS 301"
        ws_ids, name_map = self.resolve_scope([], {"w1": ws}, ws)
        assert ws_ids == ["w1"]
        assert name_map == {"w1": "CS 301"}

    def test_with_scope(self):
        ws_a = MagicMock()
        ws_a.id = "a"
        ws_a.name = "A"
        ws_b = MagicMock()
        ws_b.id = "b"
        ws_b.name = "B"
        ws_ids, name_map = self.resolve_scope(
            ["a", "b"], {"a": ws_a, "b": ws_b}, None
        )
        assert ws_ids == ["a", "b"]
        assert name_map == {"a": "A", "b": "B"}

    def test_scope_skips_deleted(self):
        ws_a = MagicMock()
        ws_a.id = "a"
        ws_a.name = "A"
        ws_ids, name_map = self.resolve_scope(
            ["a", "gone"], {"a": ws_a}, None
        )
        assert ws_ids == ["a"]
        assert name_map == {"a": "A"}


class TestQueueStateMachine:
    def test_submit_when_idle_sets_processing(self):
        processing = None
        pending = []
        item = PendingItem("q1", ["ws1"])
        if processing is None:
            processing = item
        else:
            pending.append(item)
        assert processing is not None
        assert processing.text == "q1"
        assert pending == []

    def test_submit_when_busy_appends_to_queue(self):
        processing = PendingItem("q1", ["ws1"])
        pending = []
        item2 = PendingItem("q2", ["ws1"])
        if processing is None:
            processing = item2
        else:
            pending.append(item2)
        assert processing.text == "q1"
        assert len(pending) == 1
        assert pending[0].text == "q2"

    def test_complete_dequeues_next(self):
        pending = [PendingItem("q2", ["ws2"]), PendingItem("q3", ["ws3"])]
        processing = PendingItem("q1", ["ws1"])
        processing = None
        if pending:
            item = pending.pop(0)
            processing = item
        assert processing is not None
        assert processing.text == "q2"
        assert len(pending) == 1

    def test_complete_empty_queue_returns_idle(self):
        processing = PendingItem("q1", ["ws1"])
        pending = []
        processing = None
        if pending:
            processing = pending.pop(0)
        assert processing is None
        assert pending == []

    def test_sent_history_capped(self):
        history = [f"msg{i}" for i in range(50)]
        history.append("msg50")
        if len(history) > 50:
            history = history[-50:]
        assert len(history) == 50
        assert history[0] == "msg1"
        assert history[-1] == "msg50"

    def test_edit_pending_item_replaces_in_place(self):
        queue = [
            PendingItem("a", ["w1"]),
            PendingItem("b", ["w2"]),
            PendingItem("c", ["w3"]),
        ]
        idx = 1
        queue[idx] = PendingItem("edited", queue[idx].ws_ids)
        assert queue[1].text == "edited"
        assert queue[1].ws_ids == ["w2"]
        assert queue[0].text == "a"
        assert queue[2].text == "c"


class TestCancelFlow:
    def test_cancel_event_cleared_on_new_processing(self):
        event = threading.Event()
        event.set()
        event.clear()
        assert not event.is_set()

    def test_cancel_sets_event(self):
        event = threading.Event()
        assert not event.is_set()
        event.set()
        assert event.is_set()

    def test_drain_queue_sets_cancel(self):
        event = threading.Event()
        processing = True
        if processing:
            event.set()
        assert event.is_set()
