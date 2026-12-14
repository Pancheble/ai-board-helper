from datetime import datetime
from pathlib import Path

from flask.testing import FlaskClient

from app import create_app
from app.llm import FakeLLMClient


def make_client(tmp_path: Path) -> FlaskClient:
    return create_app(str(tmp_path / "test.db"), llm=FakeLLMClient()).test_client()


def post_json(client: FlaskClient, **fields: object) -> dict:
    body = {"title": "제목", "body": "본문", "author": "student01", "tags": ["RAG"]} | fields
    response = client.post("/api/posts", json=body)
    assert response.status_code == 201
    return response.get_json()


def test_create_then_detail(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    created = post_json(client)

    response = client.get(f"/api/posts/{created['id']}")

    assert response.status_code == 200
    data = response.get_json()
    assert data["title"] == "제목"
    assert data["body"] == "본문"
    assert data["tags"] == ["RAG"]
    assert data["comments"] == []
    datetime.fromisoformat(data["created_at"])  # ISO 8601인지 확인


def test_list_is_newest_first(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    first = post_json(client, title="첫 글")
    second = post_json(client, title="둘째 글")

    posts = client.get("/api/posts").get_json()["posts"]

    assert [p["id"] for p in posts] == [second["id"], first["id"]]
    assert "body" not in posts[0]


def test_missing_post_is_404(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.get("/api/posts/999")

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "NOT_FOUND"


def test_blank_fields_are_400(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.post("/api/posts", json={"title": "  ", "body": "본문", "author": "a"})

    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["message"] == "제목을 입력해 주세요"


def test_body_is_shown_as_text(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_json(client, body="<script>alert(1)</script>")

    html = client.get("/posts/1").get_data(as_text=True)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_web_form_blocks_blank_title(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.post("/posts/new", data={"title": " ", "body": "본문", "author": "a"})

    assert response.status_code == 400
    assert "제목을 입력해 주세요" in response.get_data(as_text=True)
    assert client.get("/api/posts").get_json()["posts"] == []


def test_web_form_saves_and_redirects(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.post(
        "/posts/new",
        data={"title": "안녕", "body": "내용", "author": "a", "tags": "RAG, MCP"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/posts/1")
    assert client.get("/api/posts/1").get_json()["tags"] == ["RAG", "MCP"]
