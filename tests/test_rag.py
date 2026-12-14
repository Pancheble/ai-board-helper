import sqlite3
from pathlib import Path

from app import create_app
from app.llm import FakeLLMClient
from app.rag import CHUNK_OVERLAP, CHUNK_SIZE, chunk_text


def db_rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(path)
    rows = conn.execute(sql).fetchall()
    conn.close()
    return rows


def test_long_text_splits_with_overlap() -> None:
    chunks = chunk_text("가" * 1200)
    assert len(chunks) == 3
    assert all(len(c) <= CHUNK_SIZE for c in chunks)
    assert chunks[0][-CHUNK_OVERLAP:] == chunks[1][:CHUNK_OVERLAP]


def test_post_chunks_get_embeddings(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    client = create_app(str(db), llm=FakeLLMClient()).test_client()
    body = "본문 " * 300  # 약 900자
    response = client.post(
        "/api/posts", json={"title": "제목", "body": body, "author": "student01", "tags": ["RAG"]}
    )
    assert response.status_code == 201

    rows = db_rows(db, "SELECT chunk_index, length(embedding) FROM chunks ORDER BY chunk_index")
    assert len(rows) == len(chunk_text("제목\nRAG\n" + body))
    assert len(rows) >= 2
    assert all(size == 2 * 4 for _, size in rows)  # FakeLLMClient는 2차원, float32


def test_comment_rebuilds_chunks(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    client = create_app(str(db), llm=FakeLLMClient()).test_client()
    post_id = client.post(
        "/api/posts", json={"title": "제목", "body": "짧은 글", "author": "student01"}
    ).get_json()["id"]
    assert len(db_rows(db, "SELECT id FROM chunks")) == 1

    client.post(
        f"/api/posts/{post_id}/comments", json={"author": "student02", "body": "댓글 " * 200}
    )

    chunks = db_rows(db, "SELECT text FROM chunks ORDER BY chunk_index")
    assert len(chunks) > 1
    assert any("댓글" in str(text) for (text,) in chunks)
