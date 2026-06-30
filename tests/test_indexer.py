"""Tests for IndexPipeline — chunking, embedding, Chroma add."""
import tempfile
from pathlib import Path
import pytest
from assistant.indexer import IndexPipeline, chunk_text, IndexMessage


@pytest.fixture
def index_pipeline():
    with tempfile.TemporaryDirectory() as d:
        ip = IndexPipeline(persist_dir=d)
        ip.start()
        yield ip
        ip.stop()


def test_chunk_text_short():
    text = "Hello world. This is a test."
    chunks = chunk_text(text, min_chars=5, max_chars=500)
    assert len(chunks) == 1
    assert chunks[0] == text


def test_chunk_text_sentence_boundaries():
    text = "First sentence. Second sentence. Third one here."
    chunks = chunk_text(text, min_chars=5, max_chars=30)
    assert len(chunks) >= 2


def test_chunk_text_empty():
    assert chunk_text("", min_chars=5, max_chars=500) == []


def test_chunk_text_whitespace_only():
    assert chunk_text("   \n  ", min_chars=5, max_chars=500) == []


def test_index_message_creation():
    msg = IndexMessage(
        workspace_id="abc123",
        source="live",
        text="Hello world",
        timestamp=1000.0,
        duration_secs=5.0,
    )
    assert msg.workspace_id == "abc123"
    assert msg.source == "live"
