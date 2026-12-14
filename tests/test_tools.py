import json
from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app import create_app, get_db
from app.llm import FakeLLMClient
from app.tools import TOOLS, Param, Tool, call_tool


def make_app(tmp_path: Path) -> Flask:
    return create_app(str(tmp_path / "test.db"), llm=FakeLLMClient())


def insert_post(db: Any, title: str, body: str, tags: list[str], created_at: str) -> int:
    cur = db.execute(
        "INSERT INTO posts (title, body, author, tags, created_at) VALUES (?, ?, ?, ?, ?)",
        (title, body, "student01", json.dumps(tags, ensure_ascii=False), created_at),
    )
    db.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def ids(result: dict[str, Any]) -> list[int]:
    return [p["id"] for p in result["posts"]]


def test_search_by_keyword_tags_and_dates(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    with app.app_context():
        db = get_db()
        rag = insert_post(db, "RAG 질문", "임베딩이 뭐예요", ["RAG"], "2026-08-01T10:00:00")
        mcp = insert_post(db, "MCP 질문", "tool 등록", ["MCP"], "2026-08-05T09:00:00")

        assert ids(call_tool(db, "search_posts", {"query": "임베딩"})) == [rag]
        assert ids(call_tool(db, "search_posts", {"query": "TOOL"})) == [mcp]
        assert ids(call_tool(db, "search_posts", {"tags": ["MCP", "없는태그"]})) == [mcp]
        assert ids(call_tool(db, "search_posts", {"date_from": "2026-08-02"})) == [mcp]
        assert ids(call_tool(db, "search_posts", {"date_to": "2026-08-01"})) == [rag]
        assert ids(call_tool(db, "search_posts", {"query": "질문", "tags": ["RAG"]})) == [rag]


def test_search_needs_a_condition_and_a_valid_range(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    with app.app_context():
        db = get_db()
        none = call_tool(db, "search_posts", {})
        backwards = call_tool(
            db, "search_posts", {"date_from": "2026-08-05", "date_to": "2026-08-01"}
        )

    assert none == {
        "error": {
            "code": "VALIDATION_ERROR",
            "message": "검색어, 태그, 기간 중 하나는 입력해 주세요",
        }
    }
    assert backwards["error"]["code"] == "VALIDATION_ERROR"


def test_get_post_returns_body_and_comments(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    with app.app_context():
        db = get_db()
        post_id = insert_post(db, "글", "본문", ["RAG"], "2026-08-01T10:00:00")
        db.execute(
            "INSERT INTO comments (post_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            (post_id, "student02", "댓글", "2026-08-01T11:00:00"),
        )
        db.commit()

        result = call_tool(db, "get_post", {"post_id": post_id})

    assert result["title"] == "글"
    assert result["body"] == "본문"
    assert result["tags"] == ["RAG"]
    assert result["comments"] == [
        {"id": 1, "author": "student02", "body": "댓글", "created_at": "2026-08-01T11:00:00"}
    ]


def test_get_post_missing_is_not_found(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    with app.app_context():
        result = call_tool(get_db(), "get_post", {"post_id": 999})

    assert result == {"error": {"code": "NOT_FOUND", "message": "게시글을 찾을 수 없어요"}}


def test_invalid_input_is_rejected_without_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    def spy(db: Any, args: dict[str, Any], llm: Any) -> dict[str, Any]:
        calls.append(args)
        return {}

    monkeypatch.setitem(
        TOOLS,
        "spy",
        Tool("spy", "테스트용", {"post_id": Param("int", required=True, minimum=1)}, spy),
    )
    app = make_app(tmp_path)
    with app.app_context():
        db = get_db()
        wrong_type = call_tool(db, "spy", {"post_id": "1"})
        too_small = call_tool(db, "spy", {"post_id": 0})
        extra = call_tool(db, "spy", {"post_id": 1, "x": 1})
        unknown = call_tool(db, "nope", {})
        rows = db.execute("SELECT status, error_code FROM tool_calls ORDER BY id").fetchall()

    assert wrong_type["error"]["code"] == "VALIDATION_ERROR"
    assert too_small["error"]["code"] == "VALIDATION_ERROR"
    assert extra["error"]["code"] == "VALIDATION_ERROR"
    assert unknown["error"]["code"] == "VALIDATION_ERROR"
    assert calls == []
    assert [tuple(r) for r in rows] == [("error", "VALIDATION_ERROR")] * 4


def test_run_failure_has_the_same_error_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(db: Any, args: dict[str, Any], llm: Any) -> dict[str, Any]:
        raise RuntimeError("DB 경로가 여기 보이면 안 돼요")

    monkeypatch.setitem(TOOLS, "broken", Tool("broken", "테스트용", {}, broken))
    app = make_app(tmp_path)
    with app.app_context():
        result = call_tool(get_db(), "broken", {})

    assert result == {"error": {"code": "INTERNAL_ERROR", "message": "tool 실행에 실패했어요"}}


def test_success_and_failure_are_logged(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    with app.app_context():
        db = get_db()
        call_tool(db, "search_posts", {"query": "없는말"})
        call_tool(db, "get_post", {"post_id": 999}, agent_run_id=None)
        rows = db.execute(
            "SELECT tool_name, input, status, error_code, agent_run_id FROM tool_calls ORDER BY id"
        ).fetchall()

    assert [tuple(r) for r in rows] == [
        ("search_posts", '{"query": "없는말"}', "success", None, None),
        ("get_post", '{"post_id": 999}', "error", "NOT_FOUND", None),
    ]


def test_register_rejects_duplicate_names() -> None:
    from app.tools import register

    with pytest.raises(ValueError):
        register(Tool("get_post", "중복", {}, lambda db, args, llm: {}))
