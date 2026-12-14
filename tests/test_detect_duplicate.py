import json
from pathlib import Path
from typing import Any

import pytest

from app import create_app, get_db
from app.llm import FakeLLMClient
from app.rag import reindex_post
from app.tools import call_tool


class KeywordLLM(FakeLLMClient):
    """키워드 개수를 벡터로 만든다. '임베딩', 'MCP', '댓글' 순서의 3차원."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(t.count(k)) for k in ("임베딩", "MCP", "댓글")] for t in texts]


def make(tmp_path: Path) -> tuple[Any, KeywordLLM]:
    llm = KeywordLLM()
    return create_app(str(tmp_path / "test.db"), llm=llm), llm


def add_post(app: Any, llm: KeywordLLM, title: str) -> int:
    with app.app_context():
        db = get_db()
        cur = db.execute(
            "INSERT INTO posts (title, body, author, tags, created_at) VALUES (?, ?, ?, ?, ?)",
            (title, "본문", "student01", json.dumps([]), "2026-08-01T10:00:00"),
        )
        assert cur.lastrowid is not None
        reindex_post(db, llm, cur.lastrowid)
        db.commit()
        return cur.lastrowid


def test_similar_posts_come_first_with_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_MIN_SCORE", "0.3")  # 이 가짜 임베딩 점수(0.707)는 기본 0.85보다 낮다
    app, llm = make(tmp_path)
    a = add_post(app, llm, "임베딩 질문")  # 새 글과 같은 방향: 1.0
    b = add_post(app, llm, "임베딩 MCP")  # 1 / √2 ≈ 0.707
    add_post(app, llm, "MCP 질문")  # 직교: 0이라 기준선(RAG_MIN_SCORE) 밑이어서 빠진다
    with app.app_context():
        db = get_db()
        result = call_tool(
            db, "detect_duplicate", {"title": "임베딩 질문", "body": "본문"}, llm=llm
        )
        rows = db.execute("SELECT tool_name, status FROM tool_calls").fetchall()

    cands = result["candidates"]
    assert [c_["post_id"] for c_ in cands] == [a, b]
    assert cands[0]["title"] == "임베딩 질문"
    assert cands[0]["score"] == pytest.approx(1.0)
    assert cands[1]["score"] == pytest.approx(0.7071, abs=1e-4)
    assert result["likely_duplicate"] is True
    assert [tuple(r) for r in rows] == [("detect_duplicate", "success")]


def test_no_posts_gives_empty_list(tmp_path: Path) -> None:
    app, llm = make(tmp_path)
    with app.app_context():
        result = call_tool(
            get_db(), "detect_duplicate", {"title": "임베딩", "body": "본문"}, llm=llm
        )

    assert result == {"candidates": [], "likely_duplicate": False}


def test_unrelated_posts_give_empty_list(tmp_path: Path) -> None:
    app, llm = make(tmp_path)
    add_post(app, llm, "MCP 질문")  # 새 글과 겹치는 단어가 없다: 점수 0
    with app.app_context():
        result = call_tool(
            get_db(), "detect_duplicate", {"title": "임베딩 질문", "body": "본문"}, llm=llm
        )

    assert result == {"candidates": [], "likely_duplicate": False}


def test_weak_match_is_listed_but_not_marked_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_MIN_SCORE", "0.3")  # 이 가짜 임베딩 점수(0.577)는 기본 0.85보다 낮다
    app, llm = make(tmp_path)
    a = add_post(app, llm, "임베딩 MCP 댓글")  # 임베딩 한 단어만 겹친다: 1/√3 ≈ 0.577
    with app.app_context():
        result = call_tool(
            get_db(), "detect_duplicate", {"title": "임베딩 질문", "body": "본문"}, llm=llm
        )

    assert [c_["post_id"] for c_ in result["candidates"]] == [a]
    assert result["candidates"][0]["score"] == pytest.approx(0.5774, abs=1e-4)
    assert result["likely_duplicate"] is False


def test_limit_caps_candidates(tmp_path: Path) -> None:
    app, llm = make(tmp_path)
    add_post(app, llm, "임베딩 질문")
    add_post(app, llm, "임베딩 MCP")
    with app.app_context():
        result = call_tool(
            get_db(), "detect_duplicate", {"title": "임베딩", "body": "본문", "limit": 1}, llm=llm
        )

    assert len(result["candidates"]) == 1


def test_blank_title_or_body_is_rejected_without_running(tmp_path: Path) -> None:
    app, llm = make(tmp_path)
    add_post(app, llm, "임베딩 질문")
    with app.app_context():
        db = get_db()
        blank_title = call_tool(db, "detect_duplicate", {"title": " ", "body": "본문"}, llm=llm)
        blank_body = call_tool(db, "detect_duplicate", {"title": "임베딩", "body": ""}, llm=llm)
        rows = db.execute("SELECT status, error_code FROM tool_calls ORDER BY id").fetchall()

    assert blank_title["error"]["code"] == "VALIDATION_ERROR"
    assert blank_body["error"]["code"] == "VALIDATION_ERROR"
    assert [tuple(r) for r in rows] == [("error", "VALIDATION_ERROR")] * 2
