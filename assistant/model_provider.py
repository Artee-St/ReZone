"""Model provider abstraction — local GGUF and Agnes API backends with streaming."""
from __future__ import annotations
import os
import json
import ssl
import threading
from abc import ABC, abstractmethod
from typing import Iterator
from urllib.request import Request, urlopen


class RAGCancelled(Exception):
    """Raised when generation is cancelled by user."""
    pass


class ModelProvider(ABC):
    """Abstract streaming model provider."""

    @property
    @abstractmethod
    def label(self) -> str:
        """Human-readable label for status bar display."""
        ...

    @abstractmethod
    def generate(self, prompt: str,
                 cancel_event: threading.Event | None = None) -> Iterator[str]:
        """Yield tokens one at a time. Raises RAGCancelled if cancelled."""
        ...

    @abstractmethod
    def is_available(self) -> bool:
        """Check whether this provider is ready to use."""
        ...


class LocalGGUFProvider(ModelProvider):
    """llama.cpp GGUF model running locally with GPU offloading."""

    def __init__(self) -> None:
        from assistant.config import LLM_MODEL_FILE, LLM_N_GPU_LAYERS, LLM_N_CTX
        self._model_path = LLM_MODEL_FILE
        self._gpu_layers = LLM_N_GPU_LAYERS
        self._n_ctx = LLM_N_CTX
        self._llm = None

    @property
    def label(self) -> str:
        return f"local ({self._model_path.stem})"

    def is_available(self) -> bool:
        return self._model_path.exists()

    def _ensure_llm(self) -> None:
        if self._llm is not None:
            return
        from llama_cpp import Llama
        if not self._model_path.exists():
            raise FileNotFoundError(f"LLM model not found: {self._model_path}")

        gpu_layers = self._gpu_layers
        errors = []
        while gpu_layers >= 0:
            try:
                self._llm = Llama(
                    model_path=str(self._model_path),
                    n_gpu_layers=gpu_layers,
                    n_ctx=self._n_ctx,
                    verbose=False,
                )
                return
            except Exception as e:
                errors.append(f"n_gpu_layers={gpu_layers}: {e}")
                if gpu_layers == 0:
                    break
                if gpu_layers == 999:
                    gpu_layers = 0
                else:
                    break

        raise RuntimeError(
            f"Failed to load LLM model after trying: {'; '.join(errors)}"
        )

    def generate(self, prompt: str,
                 cancel_event: threading.Event | None = None) -> Iterator[str]:
        self._ensure_llm()
        output = self._llm(prompt, max_tokens=512, stop=["\n\n"], stream=True)
        for token in output:
            if cancel_event and cancel_event.is_set():
                raise RAGCancelled()
            yield token.get("choices", [{}])[0].get("text", "")


class AgnesAPIProvider(ModelProvider):
    """Agnes AI API — OpenAI-compatible chat completions with streaming."""

    def __init__(self, api_key: str = "", model: str = "") -> None:
        from assistant.config import AGNES_API_KEY, AGNES_API_ENDPOINT, AGNES_MODEL
        self.api_key = api_key or AGNES_API_KEY
        self.endpoint = AGNES_API_ENDPOINT
        self.model = model or AGNES_MODEL

    @property
    def label(self) -> str:
        return f"api ({self.model})"

    def is_available(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str,
                 cancel_event: threading.Event | None = None) -> Iterator[str]:
        """Stream chat completions via HTTP, yielding content tokens.

        Splits the structured prompt: [Role] block becomes the system message,
        everything else becomes the user message.
        """
        system_msg, user_msg = self._split_prompt(prompt)

        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
            "stream": True,
        }).encode("utf-8")

        req = Request(
            self.endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        ctx = ssl.create_default_context()
        with urlopen(req, context=ctx) as resp:
            for line in resp:
                if cancel_event and cancel_event.is_set():
                    raise RAGCancelled()
                line = line.decode("utf-8").strip()
                if not line.startswith("data: "):
                    continue
                chunk = line[6:]
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                    choices = obj.get("choices") or [{}]
                    delta = choices[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        yield content
                except (json.JSONDecodeError, IndexError, KeyError):
                    continue

    @staticmethod
    def _split_prompt(prompt: str) -> tuple[str, str]:
        """Extract [Role] from structured prompt; rest goes to user."""
        role = "You are a lecture/meeting assistant."
        user = prompt
        if "[Role]" in prompt:
            parts = prompt.split("[Role]", 1)
            after_role = parts[1] if len(parts) > 1 else ""
            if "[Task]" in after_role:
                role_text, rest = after_role.split("[Task]", 1)
                role = role_text.strip()
                user = "[Task]" + rest
            else:
                user = after_role
        return role, user
