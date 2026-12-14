import json
import urllib.error
import urllib.request
from email.message import Message
from typing import Any, Self

import pytest

from app import create_app
from app.llm import FakeLLMClient, LLMError, OpenAIClient, load_llm


class FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_fake_client_embeds_and_chats() -> None:
    fake = FakeLLMClient(reply="안녕")
    assert fake.embed(["ab", "c"]) == [[2.0, 1.0], [1.0, 1.0]]
    assert fake.chat([{"role": "user", "content": "hi"}]).content == "안녕"


def test_missing_key_explains_how_to_set_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        load_llm()


def test_base_url_defaults_to_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    client = load_llm()
    assert isinstance(client, OpenAIClient)
    assert client.base_url == "https://api.openai.com/v1"


def test_local_base_url_works_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str | None] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(req.get_header("Authorization"))
        assert req.full_url == "http://localhost:11434/v1/embeddings"
        return FakeResponse({"data": [{"index": 0, "embedding": [1.0]}]})

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:11434/v1/")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    client = load_llm()
    assert client.embed(["a"]) == [[1.0]]
    assert sent == [None]  # 키가 없으면 Authorization 헤더도 보내지 않는다


def test_env_sets_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_CHAT_MODEL", "chat-x")
    monkeypatch.setenv("OPENAI_EMBEDDING_MODEL", "emb-x")
    client = load_llm()
    assert isinstance(client, OpenAIClient)
    assert client.chat_model == "chat-x"
    assert client.embedding_model == "emb-x"


def test_openai_client_parses_embeddings_and_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, dict[str, Any], str | None]] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(
            (
                req.full_url,
                json.loads(req.data if isinstance(req.data, bytes) else b"{}"),
                req.get_header("Authorization"),
            )
        )
        if req.full_url.endswith("/embeddings"):
            return FakeResponse(
                {
                    "data": [
                        {"index": 1, "embedding": [0.0, 1.0]},
                        {"index": 0, "embedding": [1.0, 0.0]},
                    ]
                }
            )
        message = {
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "search_posts", "arguments": '{"query": "RAG"}'},
                }
            ],
        }
        return FakeResponse({"choices": [{"message": message}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = OpenAIClient("secret", "chat-x", "emb-x")

    assert client.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    reply = client.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function"}])

    assert reply.tool_calls[0].name == "search_posts"
    assert sent[0][1] == {"model": "emb-x", "input": ["a", "b"]}
    assert sent[1][1]["model"] == "chat-x"
    assert sent[1][1]["tools"] == [{"type": "function"}]
    assert sent[0][2] == "Bearer secret"


def test_http_error_hides_key(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(req: urllib.request.Request, timeout: float) -> FakeResponse:
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(LLMError, match="HTTP 401") as info:
        OpenAIClient("secret-key", "c", "e").chat([])
    assert "secret-key" not in str(info.value)


def test_ask_prints_answer(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.load_llm", lambda: FakeLLMClient(reply="답변입니다"))
    app = create_app(str(tmp_path / "t.db"))
    result = app.test_cli_runner().invoke(args=["ask", "질문"])
    assert result.exit_code == 0
    assert "답변입니다" in result.output


def test_ask_without_key_stops_with_message(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    app = create_app(str(tmp_path / "t.db"))
    result = app.test_cli_runner().invoke(args=["ask", "질문"])
    assert result.exit_code != 0
    assert "OPENAI_API_KEY" in result.output
