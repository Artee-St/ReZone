"""Audio pipeline — mic capture with VAD, ASR thread, and ring buffer."""
from __future__ import annotations
import collections
import queue
import threading
import time
from typing import Optional

import numpy as np

from assistant.config import SAMPLE_RATE, VAD_SILENCE_THRESHOLD, CHUNK_MAX_DURATION, WHISPER_LOGPROB_THRESHOLD
from assistant.indexer import IndexMessage


class RingBuffer:
    """Thread-safe ring buffer for float32 audio samples."""

    def __init__(self, capacity_seconds: int = 120) -> None:
        self._capacity = capacity_seconds * SAMPLE_RATE
        self._buffer = collections.deque(maxlen=self._capacity)
        self._lock = threading.Lock()

    def extend(self, data: np.ndarray) -> None:
        with self._lock:
            self._buffer.extend(data.tolist())

    def drain(self) -> np.ndarray:
        """Drain all samples and return as numpy array."""
        with self._lock:
            if not self._buffer:
                return np.array([], dtype=np.float32)
            data = np.array(list(self._buffer), dtype=np.float32)
            self._buffer.clear()
            return data

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)


class AudioPipeline:
    """Manages mic capture (VAD in callback) and a separate ASR thread.

    Audio callback: runs silero-vad to detect speech/silence boundaries.
    Accumulates speech segments in the ring buffer.
    ASR thread: periodically drains the buffer, runs faster-whisper,
    and pushes IndexMessages to the index queue.
    """

    def __init__(self, index_queue: queue.Queue, get_active_ws_id) -> None:
        """Args:
            index_queue: Queue to push IndexMessages to the index pipeline.
            get_active_ws_id: Callable that returns the current active workspace ID.
        """
        self._index_queue = index_queue
        self._get_active_ws_id = get_active_ws_id
        self._ring = RingBuffer()
        self._is_recording = False
        self._stream = None
        self._asr_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._whisper_model = None  # lazy-loaded
        self._vad_model = None      # lazy-loaded
        self._vad_sr = None
        self._speech_active = False
        self._silence_start: Optional[float] = None
        self._current_speech: list[float] = []
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def start(self) -> None:
        """Start mic capture and ASR thread."""
        self._load_vad()
        self._load_whisper()
        self._is_recording = True
        self._stop_event.clear()
        self._asr_thread = threading.Thread(target=self._asr_loop, daemon=True, name="asr-thread")
        self._asr_thread.start()
        self._open_mic()

    def stop(self) -> None:
        """Stop mic capture and ASR thread."""
        self._is_recording = False
        self._close_mic()
        self._stop_event.set()
        if self._asr_thread and self._asr_thread.is_alive():
            self._asr_thread.join(timeout=5.0)

    def _load_vad(self) -> None:
        """Load silero-vad model and pre-warm to avoid CUDA init in callback."""
        from silero_vad import load_silero_vad
        self._vad_model = load_silero_vad()
        self._vad_sr = SAMPLE_RATE
        # Pre-warm: PyTorch CUDA context init can take 100-500ms — doing
        # it here prevents an audio xrun (glitch) on the first callback.
        import torch
        try:
            self._vad_model(torch.zeros(512).float(), SAMPLE_RATE)
        except Exception:
            pass

    def _load_whisper(self) -> None:
        """Load faster-whisper model, auto-detecting device for safety."""
        from faster_whisper import WhisperModel
        from assistant.config import WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE_TYPE

        device = WHISPER_DEVICE
        compute = WHISPER_COMPUTE_TYPE
        if device == "cuda":
            try:
                import subprocess
                subprocess.run(
                    ["nvidia-smi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    check=True,
                )
            except (FileNotFoundError, subprocess.CalledProcessError):
                # CUDA not actually available — fall back to CPU
                device = "cpu"
                compute = "int8"

        self._whisper_model = WhisperModel(
            WHISPER_MODEL, device=device, compute_type=compute,
        )

    def _open_mic(self) -> None:
        """Open the microphone stream with callback."""
        import sounddevice as sd
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            blocksize=512,  # match VAD window for predictable callback cadence
            callback=self._audio_callback,
            dtype=np.float32,
        )
        self._stream.start()

    def _close_mic(self) -> None:
        """Close the microphone stream."""
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """sounddevice callback — runs VAD only, must not block."""
        if status:
            return  # skip on error

        audio_chunk = indata[:, 0]  # mono
        is_speech = False
        if self._vad_model is not None and len(audio_chunk) >= 512:
            try:
                import torch
                tensor = torch.from_numpy(audio_chunk[:512]).float()
                prob = self._vad_model(tensor, SAMPLE_RATE).item()
                is_speech = prob > 0.5
            except Exception:
                is_speech = True  # fallback: assume speech

        now = time.time()
        if is_speech:
            self._current_speech.extend(audio_chunk.tolist())
            self._speech_active = True
            self._silence_start = None
        elif self._speech_active:
            if self._silence_start is None:
                self._silence_start = now
            elapsed_silence = now - self._silence_start
            self._current_speech.extend(audio_chunk.tolist())
            if elapsed_silence >= VAD_SILENCE_THRESHOLD:
                self._flush_speech()
                self._speech_active = False
        else:
            pass  # silence, no active speech — drop samples

    def _flush_speech(self) -> None:
        """Push accumulated speech to the ring buffer and reset."""
        if self._current_speech:
            data = np.array(self._current_speech, dtype=np.float32)
            self._ring.extend(data)
            self._current_speech = []

    def _asr_loop(self) -> None:
        """Background thread: drain ring buffer, run Whisper, push to index queue."""
        import time as time_mod
        while not self._stop_event.is_set():
            audio = self._ring.drain()
            if len(audio) == 0:
                time_mod.sleep(0.5)
                continue

            try:
                segments, info = self._whisper_model.transcribe(
                    audio, language="en", vad_filter=False,
                )
                text = " ".join(s.text for s in segments if s.avg_logprob >= WHISPER_LOGPROB_THRESHOLD)
            except Exception:
                text = "[gap in transcription]"

            if text.strip() and text != "[gap in transcription]":
                ws_id = self._get_active_ws_id()
                if ws_id:
                    duration = len(audio) / SAMPLE_RATE
                    msg = IndexMessage(
                        workspace_id=ws_id,
                        source="live",
                        text=text.strip(),
                        timestamp=time.time(),
                        duration_secs=duration,
                    )
                    self._index_queue.put(msg)
            time_mod.sleep(0.1)
