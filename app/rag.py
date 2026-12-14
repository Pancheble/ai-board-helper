import json
import sqlite3
import struct
from datetime import datetime

from app.llm import LLMClient

CHUNK_SIZE = 500
CHUNK_OVERLAP = 50


def make_document(title: str, tags: list[str], body: str, comments: list[str]) -> str:
    """제목, 태그, 본문, 댓글을 합친 RAG 문서 한 덩어리."""
    parts = [title, " ".join(tags), body, *comments]
    return "\n".join(p for p in parts if p)


def chunk_text(text: str) -> list[str]:
    # ponytail: 글자 수로 자른다(문장이나 단어 경계를 보지 않는다). 검색 품질이 모자라면 그때 바꾼다.
    step = CHUNK_SIZE - CHUNK_OVERLAP
    chunks = []
    start = 0
    while True:
        chunks.append(text[start : start + CHUNK_SIZE])
        if start + CHUNK_SIZE >= len(text):
            return chunks
        start += step


def pack_embedding(vector: list[float]) -> bytes:
    return struct.pack(f"{len(vector)}f", *vector)


def reindex_post(db: sqlite3.Connection, llm: LLMClient, post_id: int) -> None:
    """글의 청크와 임베딩을 다시 만든다. 커밋은 부른 쪽이 한다(임베딩이 실패하면 저장도 안 된다)."""
    post = db.execute("SELECT title, body, tags FROM posts WHERE id = ?", (post_id,)).fetchone()
    comments = db.execute(
        "SELECT body FROM comments WHERE post_id = ? ORDER BY id", (post_id,)
    ).fetchall()
    text = make_document(
        post["title"],
        json.loads(post["tags"]),
        post["body"],
        [c["body"] for c in comments],
    )
    chunks = chunk_text(text)
    vectors = llm.embed(chunks)
    now = datetime.now().isoformat(timespec="seconds")
    db.execute("DELETE FROM chunks WHERE post_id = ?", (post_id,))
    db.executemany(
        "INSERT INTO chunks (post_id, chunk_index, text, embedding, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        [
            (post_id, i, chunk, pack_embedding(vec), now)
            for i, (chunk, vec) in enumerate(zip(chunks, vectors, strict=True))
        ],
    )
