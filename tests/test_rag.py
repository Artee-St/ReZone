"""Tests for RAG pipeline — normalization, merging, answer formatting, streaming, cancellation."""
import threading
from assistant.rag import normalize_scores, merge_results, Answer
from assistant.model_provider import RAGCancelled


def test_normalize_scores_simple():
    scores = [0.5, 0.8, 0.3]
    normalized = normalize_scores(scores)
    assert 0.0 <= normalized[0] <= 1.0
    assert 0.0 <= normalized[1] <= 1.0
    assert 0.0 <= normalized[2] <= 1.0
    assert normalized[1] == 1.0


def test_normalize_scores_all_same():
    scores = [0.5, 0.5, 0.5]
    normalized = normalize_scores(scores)
    assert normalized == [0.5, 0.5, 0.5]


def test_normalize_scores_single():
    scores = [0.7]
    normalized = normalize_scores(scores)
    assert normalized == [0.7]


def test_merge_results_basic():
    """Simulate Chroma results from 2 collections and merge them."""
    col1 = {
        "ids": [["id1_1", "id1_2"]],
        "documents": [["doc1 text", "doc1 text 2"]],
        "distances": [[0.2, 0.4]],
        "metadatas": [[{"t": 100.0, "source": "live"}, {"t": 200.0, "source": "live"}]],
    }
    col2 = {
        "ids": [["id2_1"]],
        "documents": [["doc2 text"]],
        "distances": [[0.1]],
        "metadatas": [[{"t": 300.0, "source": "file:lec.mp3"}]],
    }
    results_map = {
        "CS 301": col1,
        "Math 201": col2,
    }
    merged = merge_results(results_map, top_k=5)
    assert len(merged) > 0
    assert len(merged) <= 5
    for item in merged:
        assert "workspace" in item
        assert "text" in item
        assert "score" in item


def test_answer_creation():
    answer = Answer(
        text="Backpropagation computes gradients using the chain rule.",
        sources=[
            {"workspace": "CS 301", "text": "Backpropagation is...", "t": 100.0},
        ],
    )
    assert "Backpropagation" in answer.text
    assert len(answer.sources) == 1
    assert answer.sources[0]["workspace"] == "CS 301"


class FakeTokenStream:
    """Mock llama.cpp streaming output that yields token dicts."""

    def __init__(self, tokens, cancel_event=None):
        self._tokens = tokens
        self._cancel_event = cancel_event
        self._i = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self._i >= len(self._tokens):
            raise StopIteration
        if self._cancel_event and self._cancel_event.is_set():
            raise RAGCancelled()
        token = {"choices": [{"text": self._tokens[self._i]}]}
        self._i += 1
        return token


def test_rag_cancelled_exception():
    """RAGCancelled should be a simple Exception subclass."""
    exc = RAGCancelled("test")
    assert isinstance(exc, Exception)
    assert str(exc) == "test"


def test_cancel_event_stops_streaming():
    """Streaming loop should raise RAGCancelled when event is set."""
    cancel = threading.Event()
    cancel.set()
    stream = FakeTokenStream(["Hello", " world"], cancel_event=cancel)
    tokens = []
    try:
        for token in stream:
            tokens.append(token["choices"][0]["text"])
        assert False, "Should have raised RAGCancelled"
    except RAGCancelled:
        pass
    assert tokens == []


def test_no_cancel_streams_all_tokens():
    """Without cancel event, all tokens should be consumed."""
    cancel = threading.Event()
    stream = FakeTokenStream(["A", "B", "C"], cancel_event=cancel)
    tokens = []
    for token in stream:
        tokens.append(token["choices"][0]["text"])
    assert tokens == ["A", "B", "C"]
