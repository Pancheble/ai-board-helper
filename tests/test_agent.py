import json
from pathlib import Path
from typing import Any

import pytest

from app import create_app, get_db
from app.llm import ChatResponse, FakeLLMClient, ToolCall


class ScriptedLLM(FakeLLMClient):
    """chat 답을 준비한 순서대로 돌려준다. 준비한 답이 더 필요하면 실패한다."""

    def __init__(self, replies: list[ChatResponse]) -> None:
        super().__init__()
        self.replies = list(replies)
        self.tools_seen: list[Any] = []

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
    ) -> ChatResponse:
        self.chat_calls.append(messages)
        self.tools_seen.append(tools)
        return self.replies.pop(0)


def text(content: str) -> ChatResponse:
    return ChatResponse(content=content)


def call(name: str, args: dict[str, Any]) -> ChatResponse:
    return ChatResponse(
        content=None, tool_calls=[ToolCall(id="call-1", name=name, arguments=json.dumps(args))]
    )


def make(tmp_path: Path, replies: list[ChatResponse]) -> tuple[Any, ScriptedLLM]:
    llm = ScriptedLLM(replies)
    return create_app(str(tmp_path / "test.db"), llm=llm), llm


def create_post(client: Any, title: str) -> int:
    response = client.post(
        "/api/posts", json={"title": title, "body": "본문 내용", "author": "student01"}
    )
    assert response.status_code == 201
    return int(response.get_json()["id"])


@pytest.mark.parametrize(
    "request_type", ["board_qa", "duplicate_check", "writing_help", "thread_summary"]
)
def test_request_is_classified_into_one_of_four_types(tmp_path: Path, request_type: str) -> None:
    app, _ = make(tmp_path, [text(request_type), text("답변이에요")])

    data = app.test_client().post("/api/agent/run", json={"request": "요청"}).get_json()

    assert data["request_type"] == request_type
    assert data["answer"] == "답변이에요"


def test_stops_after_max_steps_and_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_MAX_STEPS", "2")
    app, llm = make(
        tmp_path,
        [
            text("board_qa"),
            call("search_posts", {"query": "가"}),
            call("search_posts", {"query": "나"}),
            text("지금까지 결과로 답해요"),
        ],
    )

    data = app.test_client().post("/api/agent/run", json={"request": "요청"}).get_json()

    assert data["answer"] == "지금까지 결과로 답해요"
    assert llm.tools_seen[-1] is None  # 마지막 답은 tool 없이 받는다
    assert len(llm.chat_calls) == 4


def test_repeated_call_is_not_run_again(tmp_path: Path) -> None:
    app, llm = make(
        tmp_path,
        [
            text("board_qa"),
            call("search_posts", {"query": "가"}),
            call("search_posts", {"query": "가"}),
            text("끝"),
        ],
    )

    app.test_client().post("/api/agent/run", json={"request": "요청"})

    with app.app_context():
        count = get_db().execute("SELECT COUNT(*) FROM tool_calls").fetchone()[0]
    assert count == 1
    tool_messages = [m for m in llm.chat_calls[-1] if m["role"] == "tool"]
    assert "REPEATED_CALL" in tool_messages[-1]["content"]


def test_failed_tool_reason_is_in_answer(tmp_path: Path) -> None:
    app, _ = make(
        tmp_path, [text("duplicate_check"), call("get_post", {"post_id": 999}), text("확인했어요")]
    )

    data = app.test_client().post("/api/agent/run", json={"request": "요청"}).get_json()

    assert "get_post" in data["answer"]
    assert "게시글을 찾을 수 없어요" in data["answer"]


def test_response_lists_tools_used_and_sources(tmp_path: Path) -> None:
    app, _ = make(
        tmp_path,
        [text("thread_summary"), call("search_posts", {"query": "임베딩"}), text("찾았어요")],
    )
    client = app.test_client()
    post_id = create_post(client, "임베딩 질문")

    data = client.post("/api/agent/run", json={"request": "임베딩"}).get_json()

    assert data["tools_used"] == ["search_posts"]
    assert {"post_id": post_id, "title": "임베딩 질문"} in data["sources"]


def test_steps_and_tool_calls_are_logged(tmp_path: Path) -> None:
    app, _ = make(
        tmp_path,
        [text("board_qa"), call("search_posts", {"query": "임베딩"}), text("찾았어요")],
    )

    data = app.test_client().post("/api/agent/run", json={"request": "임베딩"}).get_json()

    with app.app_context():
        db = get_db()
        steps = db.execute(
            "SELECT kind, tool_name FROM agent_steps WHERE run_id = ? ORDER BY step_no",
            (data["run_id"],),
        ).fetchall()
        tool_rows = db.execute("SELECT agent_run_id FROM tool_calls").fetchall()
    assert [tuple(s) for s in steps] == [
        ("classify", None),
        ("rag", None),
        ("tool", "search_posts"),
        ("final", None),
    ]
    assert [tuple(r) for r in tool_rows] == [(data["run_id"],)]


def test_empty_request_is_rejected(tmp_path: Path) -> None:
    app, llm = make(tmp_path, [])

    response = app.test_client().post("/api/agent/run", json={"request": "   "})

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "VALIDATION_ERROR"
    assert llm.chat_calls == []
