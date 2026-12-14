from pathlib import Path

from flask.testing import FlaskClient

from app import create_app
from app.llm import FakeLLMClient


def make_client(tmp_path: Path) -> FlaskClient:
    return create_app(str(tmp_path / "test.db"), llm=FakeLLMClient()).test_client()


def make_post(client: FlaskClient) -> int:
    response = client.post(
        "/api/posts", json={"title": "제목", "body": "본문", "author": "student01"}
    )
    assert response.status_code == 201
    return int(response.get_json()["id"])


def test_comment_shows_in_detail(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_id = make_post(client)

    response = client.post(
        f"/api/posts/{post_id}/comments", json={"author": "student02", "body": "답변이에요"}
    )

    assert response.status_code == 201
    created = response.get_json()
    assert created["post_id"] == post_id
    assert created["author"] == "student02"
    assert created["body"] == "답변이에요"
    detail = client.get(f"/api/posts/{post_id}").get_json()
    assert detail["comments"] == [
        {
            "id": created["id"],
            "author": "student02",
            "body": "답변이에요",
            "created_at": created["created_at"],
        }
    ]


def test_blank_comment_is_400(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_id = make_post(client)

    response = client.post(
        f"/api/posts/{post_id}/comments", json={"author": "student02", "body": "  "}
    )

    assert response.status_code == 400
    error = response.get_json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["message"] == "댓글 내용을 입력해 주세요"
    assert client.get(f"/api/posts/{post_id}").get_json()["comments"] == []


def test_comment_on_missing_post_is_404(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.post("/api/posts/999/comments", json={"author": "a", "body": "b"})

    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "NOT_FOUND"


def test_comment_body_is_shown_as_text(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_id = make_post(client)
    client.post(
        f"/api/posts/{post_id}/comments",
        json={"author": "a", "body": "<script>alert(1)</script>"},
    )

    html = client.get(f"/posts/{post_id}").get_data(as_text=True)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_web_form_adds_comment_and_shows_it(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_id = make_post(client)

    response = client.post(
        f"/posts/{post_id}/comments", data={"author": "student02", "body": "웹에서 달아요"}
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/posts/{post_id}")
    html = client.get(f"/posts/{post_id}").get_data(as_text=True)
    assert "웹에서 달아요" in html


def test_web_form_blank_comment_shows_error(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    post_id = make_post(client)

    response = client.post(f"/posts/{post_id}/comments", data={"author": "student02", "body": " "})

    assert response.status_code == 400
    html = response.get_data(as_text=True)
    assert "댓글 내용을 입력해 주세요" in html
    assert 'value="student02"' in html
