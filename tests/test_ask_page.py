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


def test_ask_page_shows_form(tmp_path: Path) -> None:
    client, _ = make(tmp_path)

    html = client.get("/ask").get_data(as_text=True)

    assert 'name="question"' in html
    assert 'id="answer"' not in html


def test_answer_and_source_link_are_shown(tmp_path: Path) -> None:
    client, _ = make(tmp_path)
    post_id = post(client, "RAG 질문")

    html = client.post("/ask", data={"question": "RAG가 뭐예요?"}).get_data(as_text=True)

    assert '<div class="body" id="answer">가짜 답변</div>' in html
    assert f'href="/posts/{post_id}"' in html
    assert "RAG 질문</a>" in html


def test_no_evidence_answer_is_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, llm = make(tmp_path)
    post(client, "글")
    monkeypatch.setenv("RAG_MIN_SCORE", "1.01")

    html = client.post("/ask", data={"question": "질문"}).get_data(as_text=True)

    assert "근거가 부족해서" in html
    assert "참고한 게시글이 없어요." in html
    assert llm.chat_calls == []


def test_blank_question_shows_error(tmp_path: Path) -> None:
    client, llm = make(tmp_path)

    response = client.post("/ask", data={"question": "  "})

    assert response.status_code == 400
    assert "질문을 입력해 주세요" in response.get_data(as_text=True)
    assert llm.chat_calls == []
