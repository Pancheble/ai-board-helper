import json
from pathlib import Path
from typing import Any

from app import create_app, get_db
from app.llm import FakeLLMClient
from app.tools import call_tool


def make(tmp_path: Path, reply: str) -> tuple[Any, FakeLLMClient]:
    llm = FakeLLMClient(reply=reply)
    return create_app(str(tmp_path / "test.db"), llm=llm), llm


def insert_post(db: Any) -> int:
    cur = db.execute(
        "INSERT INTO posts (title, body, author, tags, created_at) VALUES (?, ?, ?, ?, ?)",
        ("RAG 질문", "임베딩이 뭐예요", "student01", "[]", "2026-08-01T10:00:00"),
    )
    db.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def test_summary_includes_comment_flow(tmp_path: Path) -> None:
    app, llm = make(tmp_path, "  임베딩은 글을 숫자로 바꾸는 것이에요.  ")
    with app.app_context():
        db = get_db()
        post_id = insert_post(db)
        db.execute(
            "INSERT INTO comments (post_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            (post_id, "student02", "벡터로 바꾸는 거예요", "2026-08-01T11:00:00"),
        )
        db.commit()
        result = call_tool(db, "summarize_thread", {"post_id": post_id}, llm=llm)
        rows = db.execute("SELECT tool_name, status FROM tool_calls").fetchall()

    assert result == {"summary": "임베딩은 글을 숫자로 바꾸는 것이에요."}
    sent = json.loads(llm.chat_calls[0][1]["content"])
    assert sent["comments"] == [{"author": "student02", "body": "벡터로 바꾸는 거예요"}]
    assert [tuple(r) for r in rows] == [("summarize_thread", "success")]


def test_post_without_comments_is_summarized_from_body(tmp_path: Path) -> None:
    app, llm = make(tmp_path, "본문 요약이에요.")
    with app.app_context():
        db = get_db()
        post_id = insert_post(db)
        result = call_tool(db, "summarize_thread", {"post_id": post_id}, llm=llm)

    assert result == {"summary": "본문 요약이에요."}
    sent = json.loads(llm.chat_calls[0][1]["content"])
    assert sent["body"] == "임베딩이 뭐예요"
    assert sent["comments"] == []


def test_missing_post_is_not_found_and_skips_llm(tmp_path: Path) -> None:
    app, llm = make(tmp_path, "요약")
    with app.app_context():
        db = get_db()
        result = call_tool(db, "summarize_thread", {"post_id": 999}, llm=llm)
        rows = db.execute("SELECT tool_name, status, error_code FROM tool_calls").fetchall()

    assert result == {"error": {"code": "NOT_FOUND", "message": "게시글을 찾을 수 없어요"}}
    assert llm.chat_calls == []
    assert [tuple(r) for r in rows] == [("summarize_thread", "error", "NOT_FOUND")]


def test_empty_llm_reply_is_an_internal_error(tmp_path: Path) -> None:
    app, llm = make(tmp_path, "   ")
    with app.app_context():
        db = get_db()
        post_id = insert_post(db)
        result = call_tool(db, "summarize_thread", {"post_id": post_id}, llm=llm)

    assert result == {"error": {"code": "INTERNAL_ERROR", "message": "요약을 만들지 못했어요"}}
