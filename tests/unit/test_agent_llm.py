from types import SimpleNamespace

import pytest

from agents.errors import LLMInvalidOutputError, LLMUnavailableError
from agents.llm import GroqLLMClient, parse_json_object


class FakeCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=item))]
        )


def _client(responses, *, max_attempts=3):
    completions = FakeCompletions(responses)
    sleeps: list[float] = []
    client = GroqLLMClient(
        api_key="test-key",
        model="test-model",
        timeout_seconds=5,
        max_attempts=max_attempts,
        backoff_seconds=0.25,
        client=SimpleNamespace(chat=SimpleNamespace(completions=completions)),
        sleep=sleeps.append,
    )
    return client, completions, sleeps


def test_missing_api_key_raises_unavailable():
    client = GroqLLMClient(api_key="", model="test-model")
    with pytest.raises(LLMUnavailableError, match="GROQ_API_KEY"):
        client.complete_json(system="s", user="u")


def test_complete_json_parses_fenced_json_and_sets_json_mode():
    client, completions, sleeps = _client(['```json\n{"findings": []}\n```'])

    result = client.complete_json(system="system", user="user")

    assert result == {"findings": []}
    assert sleeps == []
    call = completions.calls[0]
    assert call["model"] == "test-model"
    assert call["temperature"] == 0
    assert call["response_format"] == {"type": "json_object"}
    assert call["timeout"] == 5
    assert call["messages"][0] == {"role": "system", "content": "system"}
    assert call["messages"][1] == {"role": "user", "content": "user"}


def test_complete_json_retries_transient_errors_then_succeeds():
    client, completions, sleeps = _client(
        [TimeoutError("timed out"), '{"ok": true}'], max_attempts=3
    )

    result = client.complete_json(system="s", user="u")

    assert result == {"ok": True}
    assert len(completions.calls) == 2
    assert sleeps == [0.25]


def test_complete_json_exhausts_transient_retries():
    client, completions, sleeps = _client(
        [TimeoutError("a"), TimeoutError("b"), TimeoutError("c")], max_attempts=3
    )

    with pytest.raises(LLMUnavailableError, match="3 attempts"):
        client.complete_json(system="s", user="u")

    assert len(completions.calls) == 3
    assert sleeps == [0.25, 0.5]


def test_complete_json_rejects_non_object_or_invalid_json():
    client, completions, sleeps = _client(["not json", "[1, 2]"], max_attempts=2)

    with pytest.raises(LLMInvalidOutputError, match="invalid JSON"):
        client.complete_json(system="s", user="u")

    assert len(completions.calls) == 2
    assert sleeps == [0.25]


def test_parse_json_object_rejects_empty_and_non_object():
    with pytest.raises(ValueError):
        parse_json_object("")
    with pytest.raises(ValueError):
        parse_json_object('"text"')
    with pytest.raises(ValueError):
        parse_json_object("```json\n[1]\n```")
