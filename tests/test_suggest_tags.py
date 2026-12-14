import json
from pathlib import Path
from typing import Any

from app import create_app, get_db
from app.llm import FakeLLMClient
from app.tools import call_tool


def make(tmp_path: Path, reply: str) -> tuple[Any, FakeLLMClient]:
    llm = FakeLLMClient(reply=reply)
    return create_app(str(tmp_path / "test.db"), llm=llm), llm


def test_blank_input_is_rejected_without_calling_llm(tmp_path: Path) -> None:
    app, llm = make(tmp_path, '{"tags": []}')
    with app.app_context():
        db = get_db()
        result = call_tool(db, "suggest_tags", {"title": "  ", "body": "본문"}, llm=llm)
        rows = db.execute("SELECT tool_name, status FROM tool_calls").fetchall()

    assert result["error"]["code"] == "VALIDATION_ERROR"
    assert llm.chat_calls == []
    assert [tuple(r) for r in rows] == [("suggest_tags", "error")]


def test_existing_tags_come_first_and_duplicates_go(tmp_path: Path) -> None:
    app, llm = make(tmp_path, '{"tags": ["새태그", "MCP", "새태그", "RAG"]}')
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO posts (title, body, author, tags, created_at) VALUES (?, ?, ?, ?, ?)",
            ("옛글", "본문", "student01", json.dumps(["RAG", "MCP"]), "2026-08-01T10:00:00"),
        )
        db.commit()
        result = call_tool(db, "suggest_tags", {"title": "tool 질문", "body": "본문"}, llm=llm)
        rows = db.execute("SELECT tool_name, status FROM tool_calls").fetchall()

    assert result == {"tags": ["MCP", "RAG", "새태그"]}
    assert len(llm.chat_calls) == 1
    assert [tuple(r) for r in rows] == [("suggest_tags", "success")]


def test_count_is_capped(tmp_path: Path) -> None:
    reply = json.dumps({"tags": [f"태그{i}" for i in range(8)]}, ensure_ascii=False)
    app, llm = make(tmp_path, reply)
    with app.app_context():
        result = call_tool(get_db(), "suggest_tags", {"title": "제목", "body": "본문"}, llm=llm)

    assert len(result["tags"]) == 5


def test_unreadable_llm_reply_is_an_internal_error(tmp_path: Path) -> None:
    app, llm = make(tmp_path, "태그는 RAG요")
    with app.app_context():
        result = call_tool(get_db(), "suggest_tags", {"title": "제목", "body": "본문"}, llm=llm)

    assert result == {"error": {"code": "INTERNAL_ERROR", "message": "태그 후보를 읽지 못했어요"}}
