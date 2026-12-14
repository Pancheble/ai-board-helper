import json
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

from app import create_app
from app.llm import ChatResponse, FakeLLMClient, ToolCall


class ScriptedLLM(FakeLLMClient):
    """chat 답을 준비한 순서대로 돌려준다(test_agent.py와 같은 방식)."""

    def __init__(self, replies: list[ChatResponse]) -> None:
        super().__init__()
        self.replies = list(replies)

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> ChatResponse:
        self.chat_calls.append(messages)
        return self.replies.pop(0)


def text(content: str) -> ChatResponse:
    return ChatResponse(content=content)


def call(name: str, args: dict[str, Any]) -> ChatResponse:
    return ChatResponse(
        content=None, tool_calls=[ToolCall(id="call-1", name=name, arguments=json.dumps(args))]
    )


def make(tmp_path: Path, replies: list[ChatResponse]) -> FlaskClient:
    return create_app(str(tmp_path / "test.db"), llm=ScriptedLLM(replies)).test_client()


def post(client: FlaskClient, title: str) -> int:
    response = client.post(
        "/api/posts", json={"title": title, "body": "본문 내용", "author": "student01"}
    )
    assert response.status_code == 201
    return int(response.get_json()["id"])


def post_count(client: FlaskClient) -> int:
    return len(client.get("/api/posts").get_json()["posts"])


CHECK_FORM = {"title": "RAG 질문", "body": "본문 내용", "tags": "RAG, MCP", "author": "student02"}


@pytest.fixture(autouse=True)
def low_min_score(monkeypatch: pytest.MonkeyPatch) -> None:
    # 가짜 임베딩 점수로도 후보가 나오게 기준을 낮춘다.
    monkeypatch.setenv("RAG_MIN_SCORE", "0")


def test_check_shows_duplicates_tags_title_and_sources(tmp_path: Path) -> None:
    client = make(
        tmp_path,
        [
            text("writing_help"),
            call("detect_duplicate", {"title": "RAG 질문", "body": "본문 내용"}),
            call("suggest_tags", {"title": "RAG 질문", "body": "본문 내용"}),
            text('{"tags": ["RAG", "임베딩"]}'),  # suggest_tags가 LLM에 묻는 답
            text("추천 제목: RAG 질문 정리"),
        ],
    )
    post(client, "RAG 질문")

    html = client.post("/posts/new/check", data=CHECK_FORM).get_data(as_text=True)

    assert "AI 점검 결과" in html
    assert "중복 가능성" in html and "RAG 질문</a>" in html
    assert "추천 태그" in html and '<span class="tag">임베딩</span>' in html
    assert "추천 제목 · AI 답변" in html and "추천 제목: RAG 질문 정리" in html
    assert "참고 게시글" in html
    assert "사용한 tool: " in html
    assert '<span class="tag">detect_duplicate</span>' in html
    assert '<span class="tag">suggest_tags</span>' in html


def test_check_does_not_save_the_post(tmp_path: Path) -> None:
    client = make(tmp_path, [text("writing_help"), text("괜찮아 보여요")])
    before = post_count(client)

    response = client.post("/posts/new/check", data=CHECK_FORM)

    assert response.status_code == 200
    assert "괜찮아 보여요" in response.get_data(as_text=True)
    assert post_count(client) == before


def test_check_keeps_typed_values_in_the_form(tmp_path: Path) -> None:
    client = make(tmp_path, [text("writing_help"), text("좋아요")])

    html = client.post("/posts/new/check", data=CHECK_FORM).get_data(as_text=True)

    assert 'value="RAG 질문"' in html
    assert "RAG, MCP" in html


def test_check_blank_title_is_refused_without_calling_llm(tmp_path: Path) -> None:
    client = make(tmp_path, [])  # 답을 준비하지 않았다. 부르면 pop에서 실패한다.

    response = client.post("/posts/new/check", data={**CHECK_FORM, "title": " "})

    assert response.status_code == 400
    assert "제목을 입력해 주세요" in response.get_data(as_text=True)


def test_summary_shows_answer_and_tools_used(tmp_path: Path) -> None:
    client = make(
        tmp_path,
        [
            text("thread_summary"),
            call("summarize_thread", {"post_id": 1}),
            text("댓글에서 임베딩 얘기가 오갔어요."),  # summarize_thread가 LLM에 묻는 답
            text("댓글 흐름 요약이에요"),
        ],
    )
    post_id = post(client, "임베딩 질문")

    html = client.post(f"/posts/{post_id}/summary").get_data(as_text=True)

    assert "<h2>AI 요약</h2>" in html
    assert "댓글 흐름 요약이에요" in html
    assert '<span class="tag">summarize_thread</span>' in html


def test_summary_of_missing_post_is_404(tmp_path: Path) -> None:
    client = make(tmp_path, [])

    assert client.post("/posts/999/summary").status_code == 404


def test_requests_name_the_four_checks_and_the_summary_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app as app_module

    sent: list[str] = []
    original = app_module.run_agent

    def spy(db: Any, llm: Any, request: str, **kwargs: Any) -> dict[str, Any]:
        sent.append(request)
        return original(db, llm, request, **kwargs)

    monkeypatch.setattr(app_module, "run_agent", spy)
    client = make(
        tmp_path, [text("writing_help"), text("좋아요"), text("thread_summary"), text("요약")]
    )
    post_id = post(client, "임베딩 질문")

    client.post("/posts/new/check", data=CHECK_FORM)
    client.post(f"/posts/{post_id}/summary")

    assert "detect_duplicate" in sent[0] and "suggest_tags" in sent[0]
    assert "추천 제목: " in sent[0] and "참고" in sent[0]
    assert "summarize_thread" in sent[1]
