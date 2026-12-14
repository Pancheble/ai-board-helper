import json
import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
from typing import Any

import click
from flask import (
    Flask,
    abort,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask.typing import ResponseReturnValue

from app.agent import run_agent
from app.llm import LLMClient, LLMError, load_llm
from app.rag import DEFAULT_MIN_SCORE, DEFAULT_TOP_K, reindex_post, search
from app.seed import seed_board

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL,
    tags TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY,
    tool_name TEXT NOT NULL,
    input TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('success', 'error')),
    error_code TEXT,
    agent_run_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY,
    request TEXT NOT NULL,
    request_type TEXT NOT NULL CHECK (
        request_type IN ('board_qa', 'duplicate_check', 'writing_help', 'thread_summary')
    ),
    answer TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_steps (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES agent_runs(id),
    step_no INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('classify', 'tool', 'rag', 'final')),
    tool_name TEXT,
    input TEXT NOT NULL,
    result_summary TEXT,
    created_at TEXT NOT NULL
);
"""

FIELD_MESSAGES = {
    "title": "제목을 입력해 주세요",
    "body": "본문을 입력해 주세요",
    "author": "작성자를 입력해 주세요",
}

COMMENT_MESSAGES = {
    "author": "작성자를 입력해 주세요",
    "body": "댓글 내용을 입력해 주세요",
}

CHECK_REQUEST = (
    "새 글을 점검해 주세요. 네 가지를 답해 주세요. "
    "1) 비슷한 글 확인: detect_duplicate로 비슷한 기존 글을 찾기. "
    "2) 태그 추천: suggest_tags로 태그 후보 고르기. "
    "3) 더 나은 제목 한 줄을 '추천 제목: ...' 형식으로 제안하기. "
    "4) 참고할 게시글: 관련 글을 search_posts나 detect_duplicate 결과에서 알려 주기."
)
SUMMARY_REQUEST = "summarize_thread로 이 게시글의 댓글 흐름을 요약해 주세요."

LIST_SQL = "SELECT * FROM posts ORDER BY created_at DESC, id DESC"


class ValidationError(Exception):
    """입력 검사에 떨어졌다. str(e)가 사용자에게 보일 말이다."""


def required_text(data: Mapping[str, Any], messages: Mapping[str, str]) -> dict[str, str]:
    # API JSON과 작성 폼이 같이 쓴다. 앞뒤 공백은 잘라서 본다.
    fields: dict[str, str] = {}
    for name, message in messages.items():
        value = data.get(name)
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            raise ValidationError(message)
        fields[name] = text
    return fields


def read_comment(data: Mapping[str, Any]) -> dict[str, str]:
    return required_text(data, COMMENT_MESSAGES)


def read_post(data: Mapping[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = required_text(data, FIELD_MESSAGES)
    fields["tags"] = read_tags(data.get("tags", []))
    return fields


def read_tags(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.split(",")
    if not isinstance(raw_tags, list):
        raise ValidationError("태그는 목록이나 쉼표로 구분한 글자여야 해요")
    return [str(t).strip() for t in raw_tags if str(t).strip()]


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(_exc: BaseException | None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def post_summary(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "author": row["author"],
        "tags": json.loads(row["tags"]),
        "created_at": row["created_at"],
    }


def comment_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "author": row["author"],
        "body": row["body"],
        "created_at": row["created_at"],
    }


def post_detail(row: sqlite3.Row) -> dict[str, Any]:
    comments = (
        get_db()
        .execute("SELECT * FROM comments WHERE post_id = ? ORDER BY id", (row["id"],))
        .fetchall()
    )
    return {
        **post_summary(row),
        "body": row["body"],
        "comments": [comment_json(c) for c in comments],
    }


def fetch_post(post_id: int) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()


def llm_client() -> LLMClient:
    # 테스트는 create_app(llm=...)로 가짜를 넣는다. 없으면 환경 변수의 OpenAI 키를 쓴다.
    llm = current_app.config["LLM"]
    return llm if llm is not None else load_llm()


def save_comment(post_id: int, fields: dict[str, str]) -> sqlite3.Row:
    db = get_db()
    cur = db.execute(
        "INSERT INTO comments (post_id, author, body, created_at) VALUES (?, ?, ?, ?)",
        (
            post_id,
            fields["author"],
            fields["body"],
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    reindex_post(db, llm_client(), post_id)
    db.commit()
    row = db.execute("SELECT * FROM comments WHERE id = ?", (cur.lastrowid,)).fetchone()
    assert row is not None
    return row


def render_detail(
    row: sqlite3.Row,
    error: str | None = None,
    form: Mapping[str, str] | None = None,
    summary: dict[str, Any] | None = None,
) -> str:
    return render_template(
        "detail.html", post=post_detail(row), error=error, form=form or {}, summary=summary
    )


def save_post(fields: dict[str, Any]) -> int:
    db = get_db()
    cur = db.execute(
        "INSERT INTO posts (title, body, author, tags, created_at) VALUES (?, ?, ?, ?, ?)",
        (
            fields["title"],
            fields["body"],
            fields["author"],
            json.dumps(fields["tags"], ensure_ascii=False),
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    assert cur.lastrowid is not None
    reindex_post(db, llm_client(), cur.lastrowid)
    db.commit()
    return cur.lastrowid


def rag_top_k() -> int:
    return int(os.environ.get("RAG_TOP_K", DEFAULT_TOP_K))


def rag_min_score() -> float:
    return float(os.environ.get("RAG_MIN_SCORE", DEFAULT_MIN_SCORE))


def api_error(code: str, message: str, status: int) -> ResponseReturnValue:
    return jsonify({"error": {"code": code, "message": message}}), status


def answer_question(text: str) -> dict[str, Any]:
    """질문에 게시글 근거로 답한다. API와 AI 도우미 화면이 같이 쓴다."""
    db = get_db()
    llm = llm_client()
    min_score = rag_min_score()
    hits = [h for h in search(db, llm, text, rag_top_k()) if h.score >= min_score]
    if not hits:
        # 근거가 약하면 LLM을 부르지 않는다.
        return {
            "answer": "근거가 부족해서 답할 수 없어요. 게시판에 관련 글이 없어요.",
            "evidence_found": False,
            "sources": [],
        }
    sources = []
    context = []
    for h in hits:
        row = fetch_post(h.post_id)
        assert row is not None
        sources.append({"post_id": h.post_id, "title": row["title"]})
        context.append(f"[게시글 {h.post_id}] {row['title']}\n{h.text}")
    reply = llm.chat(
        [
            {
                "role": "system",
                "content": "게시판 글 내용만 근거로 질문에 답해. 내용에 없으면 모른다고 해.",
            },
            {"role": "user", "content": "\n\n".join(context) + f"\n\n질문: {text}"},
        ]
    )
    return {"answer": reply.content or "", "evidence_found": True, "sources": sources}


def create_app(db_path: str | None = None, llm: LLMClient | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DATABASE"] = db_path or "board.db"
    app.config["LLM"] = llm
    with closing(sqlite3.connect(app.config["DATABASE"])) as conn:
        conn.executescript(SCHEMA)
    app.teardown_appcontext(close_db)

    @app.errorhandler(LLMError)
    def llm_failed(e: LLMError) -> ResponseReturnValue:
        # 임베딩이 실패하면 글이나 댓글도 저장하지 않는다(save_* 안에서 커밋 전에 실패한다).
        return api_error("INTERNAL_ERROR", str(e), 500)

    @app.get("/")
    def index() -> str:
        rows = get_db().execute(LIST_SQL).fetchall()
        return render_template("index.html", posts=[post_summary(r) for r in rows])

    @app.route("/posts/new", methods=["GET", "POST"])
    def new_post() -> ResponseReturnValue:
        if request.method == "GET":
            return render_template("new.html", error=None, form={})
        try:
            fields = read_post(request.form)
        except ValidationError as e:
            return render_template("new.html", error=str(e), form=request.form), 400
        return redirect(url_for("post_page", post_id=save_post(fields)))

    @app.get("/posts/<int:post_id>")
    def post_page(post_id: int) -> str:
        row = fetch_post(post_id)
        if row is None:
            abort(404)
        return render_detail(row)

    @app.post("/posts/<int:post_id>/comments")
    def new_comment(post_id: int) -> ResponseReturnValue:
        row = fetch_post(post_id)
        if row is None:
            abort(404)
        try:
            fields = read_comment(request.form)
        except ValidationError as e:
            return render_detail(row, error=str(e), form=request.form), 400
        save_comment(post_id, fields)
        return redirect(url_for("post_page", post_id=post_id))

    @app.post("/posts/new/check")
    def check_post_page() -> ResponseReturnValue:
        # AI는 제안만 한다. 여기서는 글을 저장하지 않는다.
        try:
            fields = required_text(
                request.form, {"title": FIELD_MESSAGES["title"], "body": FIELD_MESSAGES["body"]}
            )
        except ValidationError as e:
            return render_template("new.html", error=str(e), form=request.form), 400
        draft = {**fields, "tags": read_tags(request.form.get("tags", ""))}
        result = run_agent(get_db(), llm_client(), CHECK_REQUEST, draft=draft)
        return render_template("new.html", error=None, form=request.form, check=result)

    @app.post("/posts/<int:post_id>/summary")
    def summary_page(post_id: int) -> ResponseReturnValue:
        row = fetch_post(post_id)
        if row is None:
            abort(404)
        result = run_agent(get_db(), llm_client(), SUMMARY_REQUEST, post_id=post_id)
        return render_detail(row, summary=result)

    @app.get("/api/posts")
    def api_list() -> ResponseReturnValue:
        rows = get_db().execute(LIST_SQL).fetchall()
        return jsonify({"posts": [post_summary(r) for r in rows]})

    @app.get("/api/posts/<int:post_id>")
    def api_detail(post_id: int) -> ResponseReturnValue:
        row = fetch_post(post_id)
        if row is None:
            return api_error("NOT_FOUND", "게시글을 찾을 수 없어요", 404)
        return jsonify(post_detail(row))

    @app.post("/api/posts")
    def api_create() -> ResponseReturnValue:
        data = request.get_json(silent=True)
        try:
            if not isinstance(data, dict):
                raise ValidationError("요청 본문은 JSON 객체여야 해요")
            fields = read_post(data)
        except ValidationError as e:
            return api_error("VALIDATION_ERROR", str(e), 400)
        row = fetch_post(save_post(fields))
        assert row is not None
        return jsonify(post_detail(row)), 201

    @app.post("/api/posts/<int:post_id>/comments")
    def api_comment(post_id: int) -> ResponseReturnValue:
        if fetch_post(post_id) is None:
            return api_error("NOT_FOUND", "게시글을 찾을 수 없어요", 404)
        data = request.get_json(silent=True)
        try:
            if not isinstance(data, dict):
                raise ValidationError("요청 본문은 JSON 객체여야 해요")
            fields = read_comment(data)
        except ValidationError as e:
            return api_error("VALIDATION_ERROR", str(e), 400)
        row = save_comment(post_id, fields)
        return jsonify({**comment_json(row), "post_id": post_id}), 201

    @app.post("/api/rag/ask")
    def api_ask() -> ResponseReturnValue:
        data = request.get_json(silent=True)
        question = data.get("question") if isinstance(data, dict) else None
        text = question.strip() if isinstance(question, str) else ""
        if not text:
            return api_error("VALIDATION_ERROR", "질문을 입력해 주세요", 400)
        return jsonify(answer_question(text))

    @app.post("/api/agent/run")
    def api_agent_run() -> ResponseReturnValue:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return api_error("VALIDATION_ERROR", "요청 본문은 JSON 객체여야 해요", 400)
        text = data.get("request")
        text = text.strip() if isinstance(text, str) else ""
        if not text:
            return api_error("VALIDATION_ERROR", "요청을 입력해 주세요", 400)
        post_id = data.get("post_id")
        if post_id is not None and (
            isinstance(post_id, bool) or not isinstance(post_id, int) or post_id < 1
        ):
            return api_error("VALIDATION_ERROR", "post_id는 1 이상의 정수여야 해요", 400)
        draft = data.get("draft")
        if draft is not None and not (
            isinstance(draft, dict)
            and isinstance(draft.get("title"), str)
            and isinstance(draft.get("body"), str)
            and isinstance(draft.get("tags", []), list)
        ):
            return api_error(
                "VALIDATION_ERROR", "draft는 title, body, tags를 가진 객체여야 해요", 400
            )
        return jsonify(run_agent(get_db(), llm_client(), text, post_id, draft))

    @app.route("/ask", methods=["GET", "POST"])
    def ask_page() -> ResponseReturnValue:
        if request.method == "GET":
            return render_template("ask.html", question="", result=None, error=None)
        question = request.form.get("question", "").strip()
        if not question:
            error = "질문을 입력해 주세요"
            return render_template("ask.html", question="", result=None, error=error), 400
        result = answer_question(question)
        return render_template("ask.html", question=question, result=result, error=None)

    @app.cli.command("seed")
    def seed_command() -> None:
        """게시글 seed 30개를 넣는다. 같은 제목은 넘어간다."""
        try:
            llm = llm_client()
        except LLMError as e:
            raise click.ClickException(str(e)) from e
        db = get_db()
        print(f"게시글 {seed_board(db)}개를 넣었어요")
        for (post_id,) in db.execute("SELECT id FROM posts").fetchall():
            reindex_post(db, llm, post_id)
        db.commit()

    @app.cli.command("ask")
    @click.argument("question")
    def ask_command(question: str) -> None:
        """질문 하나를 LLM에 보내고 답을 출력한다(LLM 연결 확인용)."""
        try:
            reply = load_llm().chat([{"role": "user", "content": question}])
        except LLMError as e:
            raise click.ClickException(str(e)) from e
        click.echo(reply.content or "")

    return app
