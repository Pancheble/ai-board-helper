from pathlib import Path

import pytest
from flask.testing import FlaskClient

from app import create_app
from app.llm import FakeLLMClient


def make(tmp_path: Path) -> tuple[FlaskClient, FakeLLMClient]:
    llm = FakeLLMClient(reply="가짜 답변")
    return create_app(str(tmp_path / "test.db"), llm=llm).test_client(), llm


def post(client: FlaskClient, title: str) -> int:
    response = client.post(
        "/api/posts", json={"title": title, "body": "본문 내용", "author": "student01"}
    )
    assert response.status_code == 201
    return int(response.get_json()["id"])


def test_relevant_post_is_answered_with_sources(tmp_path: Path) -> None:
    client, llm = make(tmp_path)
    post_id = post(client, "RAG 질문")

    response = client.post("/api/rag/ask", json={"question": "RAG가 뭐예요?"})

    assert response.status_code == 200
    data = response.get_json()
    assert data["answer"] == "가짜 답변"
    assert data["evidence_found"] is True
    assert data["sources"] == [{"post_id": post_id, "title": "RAG 질문"}]
    assert len(llm.chat_calls) == 1


def test_new_post_is_found_by_next_question(tmp_path: Path) -> None:
    client, _ = make(tmp_path)
    post(client, "첫 글")
    post_id = post(client, "방금 쓴 글")

    data = client.post("/api/rag/ask", json={"question": "방금"}).get_json()

    assert post_id in [s["post_id"] for s in data["sources"]]


def test_no_evidence_skips_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, llm = make(tmp_path)
    post(client, "글")
    monkeypatch.setenv("RAG_MIN_SCORE", "1.01")  # 가짜 점수는 1이 최대라 기준을 못 넘는다

    data = client.post("/api/rag/ask", json={"question": "질문"}).get_json()

    assert data["evidence_found"] is False
    assert data["sources"] == []
    assert "근거가 부족" in data["answer"]
    assert llm.chat_calls == []


def test_empty_board_has_no_evidence(tmp_path: Path) -> None:
    client, llm = make(tmp_path)

    data = client.post("/api/rag/ask", json={"question": "질문"}).get_json()

    assert data["evidence_found"] is False
    assert llm.chat_calls == []


def test_top_k_comes_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = make(tmp_path)
    for i in range(3):
        post(client, f"글 {i}")
    monkeypatch.setenv("RAG_TOP_K", "1")
    monkeypatch.setenv("RAG_MIN_SCORE", "0.3")  # 가짜 임베딩 점수(0.79쯤)가 기본 0.85보다 낮다

    data = client.post("/api/rag/ask", json={"question": "글"}).get_json()

    assert len(data["sources"]) == 1


def test_blank_question_is_rejected(tmp_path: Path) -> None:
    client, llm = make(tmp_path)

    response = client.post("/api/rag/ask", json={"question": "   "})

    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "VALIDATION_ERROR"
    assert llm.chat_calls == []
