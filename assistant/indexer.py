"""Index pipeline — chunking, embedding, and Chroma vector store management."""
from __future__ import annotations
import logging
import re
import itertools
import threading
import queue
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

import chromadb
from sentence_transformers import SentenceTransformer

from assistant.config import (
    EMBEDDING_MODEL, CHROMA_PERSIST_DIR, MAX_CHUNKS_PER_WORKSPACE,
    CHUNK_WARN_THRESHOLD, CHUNK_MAX_DURATION,
)


@dataclass
class IndexMessage:
    """Message from ASR thread or file ingestion to the index pipeline."""
    workspace_id: str
    source: str           # "live" | "file:<filename>"
    text: str
    timestamp: float
    duration_secs: float


def chunk_text(text: str, min_chars: int = 10, max_chars: int = 600) -> list[str]:
    """Split text into chunks at sentence boundaries.

    Accumulates sentences until the chunk approaches max_chars,
    then splits at the next sentence boundary.
    """
    text = text.strip()
    if not text:
        return []

    # Split on sentence boundaries (., !, ? followed by space or end)
    sentences = re.split(r'(?<=[.!?])\s+', text)
    chunks = []
    current = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(current) + len(sent) <= max_chars:
            current = (current + " " + sent).strip()
        else:
            if len(current) >= min_chars:
                chunks.append(current)
            current = sent
    if len(current) >= min_chars:
        chunks.append(current)
    elif current and chunks:
        # Append short trailing text to the last chunk
        chunks[-1] = (chunks[-1] + " " + current).strip()
    return chunks


class IndexPipeline:
    """Manages embedding model and Chroma client. Runs a background thread
    that consumes IndexMessages from a queue and indexes them."""

    def __init__(self, persist_dir: Optional[Path] = None,
                 on_index: callable = None) -> None:
        self._persist_dir = str(persist_dir or CHROMA_PERSIST_DIR)
        self._embedder: Optional[SentenceTransformer] = None
        self._chroma_client: Optional[chromadb.PersistentClient] = None
        self._collections: dict[str, chromadb.Collection] = {}
        self._queue: queue.Queue[IndexMessage] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._warned_collections: set[str] = set()
        self._lock = threading.Lock()   # protects _collections dict
        self._on_index = on_index       # callback(workspace_id, entry_dict) after each index
        self._id_counter = itertools.count()  # monotonic chunk ID counter

    @property
    def queue(self) -> queue.Queue:
        return self._queue

    def start(self) -> None:
        """Load models and start the background index thread."""
        self._embedder = SentenceTransformer(EMBEDDING_MODEL)
        self._chroma_client = chromadb.PersistentClient(path=self._persist_dir)
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="index-thread")
        self._thread.start()

    def stop(self) -> None:
        """Signal the index thread to stop and wait for it to finish."""
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def get_or_create_collection(self, workspace_id: str) -> chromadb.Collection:
        """Get or create a Chroma collection for a workspace. Thread-safe."""
        with self._lock:
            if workspace_id not in self._collections:
                name = f"ws_{workspace_id}"
                self._collections[workspace_id] = self._chroma_client.get_or_create_collection(name=name)
            return self._collections[workspace_id]

    def delete_collection(self, workspace_id: str) -> None:
        """Delete a workspace's Chroma collection."""
        with self._lock:
            if workspace_id in self._collections:
                del self._collections[workspace_id]
            try:
                self._chroma_client.delete_collection(name=f"ws_{workspace_id}")
            except Exception:
                pass  # collection may not exist yet

    def add(self, msg: IndexMessage) -> None:
        """Queue an index message for processing."""
        self._queue.put(msg)

    def add_sync(self, msg: IndexMessage) -> None:
        """Index a message synchronously (for tests or blocking use)."""
        self._process_message(msg)

    def query(self, workspace_id: str, query_text: str, n_results: int = 5) -> dict:
        """Query a workspace's Chroma collection. Returns Chroma results dict."""
        collection = self.get_or_create_collection(workspace_id)
        if collection.count() == 0:
            return {"ids": [[]], "documents": [[]], "distances": [[]], "metadatas": [[]]}
        q_emb = self._embedder.encode(query_text).tolist()
        return collection.query(query_embeddings=[q_emb], n_results=n_results)

    def _run(self) -> None:
        """Background thread: consume queue and index messages."""
        while not self._stop_event.is_set():
            try:
                msg = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._process_message(msg)
            except Exception:
                logger.exception(
                    "IndexPipeline: failed to index message ws=%s source=%s text[:50]=%r",
                    msg.workspace_id, msg.source, msg.text[:50],
                )

    def _process_message(self, msg: IndexMessage) -> None:
        """Chunk, embed, and add a single message to Chroma."""
        chunks = chunk_text(msg.text)
        if not chunks:
            return
        collection = self.get_or_create_collection(msg.workspace_id)
        count = collection.count()
        if count >= MAX_CHUNKS_PER_WORKSPACE * CHUNK_WARN_THRESHOLD:
            if msg.workspace_id not in self._warned_collections:
                logger.warning("Workspace %s at %.0f%% capacity (%d/%d chunks)",
                               msg.workspace_id, CHUNK_WARN_THRESHOLD * 100,
                               count, MAX_CHUNKS_PER_WORKSPACE)
                self._warned_collections.add(msg.workspace_id)
        if count >= MAX_CHUNKS_PER_WORKSPACE:
            return  # drop, collection full

        embeddings = self._embedder.encode(chunks).tolist()
        # Use monotonic counter to avoid timestamp collisions
        ids = [f"{msg.workspace_id}_{next(self._id_counter)}_{i}" for i in range(len(chunks))]
        metadatas = [
            {"t": msg.timestamp, "source": msg.source, "duration": msg.duration_secs}
            for _ in chunks
        ]
        # Retry on transient SQLite lock contention — Chroma uses a single
        # connection shared across threads
        for attempt in range(3):
            try:
                collection.add(ids=ids, documents=chunks, embeddings=embeddings, metadatas=metadatas)
                break
            except Exception:
                if attempt < 2:
                    logger.debug("Chroma add retry %d/3 for ws=%s", attempt + 1, msg.workspace_id)
                    import time as _time
                    _time.sleep(0.1 * (attempt + 1))
                else:
                    raise

        # Notify downstream (workspace manager) about indexed chunks
        if self._on_index:
            for i, chunk_txt in enumerate(chunks):
                self._on_index(msg.workspace_id, {
                    "text": chunk_txt,
                    "t": msg.timestamp,
                    "source": msg.source,
                    "duration": msg.duration_secs,
                })
