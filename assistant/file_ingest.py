"""File ingestion — transcribe audio files and feed into the index pipeline."""
from __future__ import annotations
import os
import queue
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

from assistant.config import SAMPLE_RATE, WHISPER_LOGPROB_THRESHOLD
from assistant.indexer import IndexMessage


class FileIngestion:
    """Handles audio file transcription on a worker thread with progress reporting."""

    SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".opus"}

    def __init__(self, index_queue: queue.Queue, get_active_ws_id, whisper_model=None) -> None:
        """Args:
            index_queue: Queue for IndexMessages.
            get_active_ws_id: Callable returning the current workspace ID.
            whisper_model: Shared faster-whisper model (or None to lazy-load).
        """
        self._index_queue = index_queue
        self._get_active_ws_id = get_active_ws_id
        self._whisper_model = whisper_model
        self._vad_model = None
        self._lock = threading.Lock()
        self._progress: float = 0.0
        self._current_file: str = ""
        self._running = False

    @property
    def progress(self) -> float:
        with self._lock:
            return self._progress

    @property
    def current_file(self) -> str:
        with self._lock:
            return self._current_file

    @property
    def is_running(self) -> bool:
        return self._running

    def ingest(self, filepath: str, workspace_id: str) -> None:
        """Start file ingestion on a background thread. Non-blocking."""
        if self._running:
            raise RuntimeError("Ingestion already in progress")
        thread = threading.Thread(
            target=self._ingest_worker,
            args=(filepath, workspace_id),
            daemon=True,
            name="file-ingest",
        )
        thread.start()

    def _ingest_worker(self, filepath: str, workspace_id: str) -> None:
        """Worker: load audio, VAD split, transcribe, push to index queue."""
        self._running = True
        filename = os.path.basename(filepath)
        with self._lock:
            self._current_file = filename
            self._progress = 0.0

        try:
            path = Path(filepath)
            if not path.exists():
                return
            if path.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
                return

            import librosa
            audio, sr = librosa.load(str(path), sr=SAMPLE_RATE, mono=True)

            self._load_vad()
            if self._whisper_model is None:
                self._load_whisper()

            segments = self._vad_split(audio)
            total_segments = len(segments)

            if total_segments == 0:
                return

            whisper_lock = threading.Lock()
            for i, seg_audio in enumerate(segments):
                with whisper_lock:
                    try:
                        segs, _ = self._whisper_model.transcribe(
                            seg_audio, language="en",
                        )
                        text = " ".join(
                            s.text for s in segs if s.avg_logprob >= WHISPER_LOGPROB_THRESHOLD
                        )
                    except Exception:
                        text = "[gap in transcription]"

                if text.strip() and text != "[gap in transcription]":
                    seg_duration = len(seg_audio) / SAMPLE_RATE
                    msg = IndexMessage(
                        workspace_id=workspace_id,
                        source=f"file:{filename}",
                        text=text.strip(),
                        timestamp=time.time(),
                        duration_secs=seg_duration,
                    )
                    self._index_queue.put(msg)

                with self._lock:
                    self._progress = (i + 1) / total_segments

        except Exception:
            pass
        finally:
            with self._lock:
                self._progress = 1.0
                self._current_file = ""
            self._running = False

    def _load_vad(self) -> None:
        if self._vad_model is not None:
            return
        from silero_vad import load_silero_vad
        self._vad_model = load_silero_vad()

    def _load_whisper(self) -> None:
        from faster_whisper import WhisperModel
        from assistant.config import WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE_TYPE
        self._whisper_model = WhisperModel(
            WHISPER_MODEL, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE_TYPE
        )

    def _vad_split(self, audio: np.ndarray) -> list[np.ndarray]:
        """Split audio into speech segments using VAD.

        Uses silero-vad get_speech_timestamps for robust speech detection
        rather than a per-window rolling average which is overly strict.
        """
        import torch
        from silero_vad import get_speech_timestamps

        tensor = torch.from_numpy(audio).float()
        try:
            segments_meta = get_speech_timestamps(
                tensor, self._vad_model,
                sampling_rate=SAMPLE_RATE,
                threshold=0.3,
                return_seconds=False,
            )
        except Exception:
            return []   # VAD unavailable, return empty

        segments = []
        for seg in segments_meta:
            start = seg["start"]
            end = seg["end"]
            if end - start >= SAMPLE_RATE * 0.5:  # min 0.5s
                segments.append(audio[start:end])

        return segments
