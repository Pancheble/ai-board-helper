import sqlite3
from pathlib import Path

from app import create_app
from app.llm import FakeLLMClient
from app.seed import SEED_POSTS


def test_seed_command_twice_keeps_counts(tmp_path: Path) -> None:
    db = str(tmp_path / "test.db")
    runner = create_app(db, llm=FakeLLMClient()).test_cli_runner()

    assert runner.invoke(args=["seed"]).exit_code == 0
    assert runner.invoke(args=["seed"]).exit_code == 0

    conn = sqlite3.connect(db)
    posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    comments = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
    chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    conn.close()
    assert posts == len(SEED_POSTS) >= 30
    assert comments > 0
    assert chunks >= posts


def test_seed_covers_four_topics() -> None:
    topics = {tags[0] for _, tags, _, _ in SEED_POSTS}
    assert topics == {"정글 Q&A", "알고리즘", "운영체제·네트워크", "프로젝트 회고"}
