"""Tests for model providers — local GGUF and Agnes API."""
import threading
import pytest
from assistant.model_provider import (
    ModelProvider, LocalGGUFProvider, AgnesAPIProvider, RAGCancelled,
)


class FakeProvider(ModelProvider):
    """Fake provider that yields preset tokens for testing."""

    def __init__(self, tokens=None, label="fake", available=True):
        self._tokens = tokens or ["Hello", " world"]
        self._label = label
        self._available = available

    @property
    def label(self) -> str:
        return self._label

    def is_available(self) -> bool:
        return self._available

    def generate(self, prompt, cancel_event=None):
        for t in self._tokens:
            if cancel_event and cancel_event.is_set():
                raise RAGCancelled()
            yield t


class TestFakeProvider:
    def test_yields_tokens(self):
        p = FakeProvider(["A", "B", "C"])
        tokens = list(p.generate("test"))
        assert tokens == ["A", "B", "C"]

    def test_cancel_stops_generation(self):
        cancel = threading.Event()
        cancel.set()
        p = FakeProvider(["A", "B", "C"])
        tokens = []
        with pytest.raises(RAGCancelled):
            for t in p.generate("test", cancel_event=cancel):
                tokens.append(t)
        assert tokens == []

    def test_no_cancel_yields_all(self):
        cancel = threading.Event()
        p = FakeProvider(["X", "Y"])
        tokens = list(p.generate("test", cancel_event=cancel))
        assert tokens == ["X", "Y"]

    def test_label_and_available(self):
        p = FakeProvider(label="test_model", available=True)
        assert p.label == "test_model"
        assert p.is_available() is True

        p2 = FakeProvider(available=False)
        assert p2.is_available() is False


class TestAgnesPromptSplit:
    def test_no_role_tag_uses_whole_prompt_as_user(self):
        role, user = AgnesAPIProvider._split_prompt("Just a question")
        assert role == "You are a lecture/meeting assistant."
        assert user == "Just a question"

    def test_role_and_task_split(self):
        prompt = """[Role]
You are a helpful tutor.

[Task]
Explain backpropagation.

[Context]
Some context here.

Question: What is backpropagation?
Answer:"""
        role, user = AgnesAPIProvider._split_prompt(prompt)
        assert "helpful tutor" in role
        assert "[Task]" in user
        assert "Explain backpropagation" in user

    def test_role_only_no_task(self):
        prompt = "[Role] You are a math teacher. The rest is just text."
        role, user = AgnesAPIProvider._split_prompt(prompt)
        # Without [Task] tag after [Role], role stays default; [Role] block becomes user content
        assert role == "You are a lecture/meeting assistant."
        assert "The rest is just text." in user


class TestRAGCancelled:
    def test_is_exception(self):
        exc = RAGCancelled("stopped")
        assert isinstance(exc, Exception)
        assert str(exc) == "stopped"

    def test_raise_and_catch(self):
        with pytest.raises(RAGCancelled):
            raise RAGCancelled()
