import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
from typing import Any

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

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL,
    tags TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

FIELD_MESSAGES = {
    "title": "제목을 입력해 주세요",
    "body": "본문을 입력해 주세요",
    "author": "작성자를 입력해 주세요",
}

LIST_SQL = "SELECT * FROM posts ORDER BY created_at DESC, id DESC"


class ValidationError(Exception):
    """입력 검사에 떨어졌다. str(e)가 사용자에게 보일 말이다."""


def read_post(data: Mapping[str, Any]) -> dict[str, Any]:
    # API JSON과 작성 폼이 같이 쓴다. 앞뒤 공백은 잘라서 본다.
    fields: dict[str, Any] = {}
    for name, message in FIELD_MESSAGES.items():
        value = data.get(name)
        text = value.strip() if isinstance(value, str) else ""
        if not text:
            raise ValidationError(message)
        fields[name] = text
    raw_tags = data.get("tags", [])
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.split(",")
    if not isinstance(raw_tags, list):
        raise ValidationError("태그는 목록이나 쉼표로 구분한 글자여야 해요")
    fields["tags"] = [str(t).strip() for t in raw_tags if str(t).strip()]
    return fields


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


def post_detail(row: sqlite3.Row) -> dict[str, Any]:
    # ponytail: 댓글 테이블은 댓글 이슈에서 붙인다. 지금은 항상 빈 목록.
    return {**post_summary(row), "body": row["body"], "comments": []}


def fetch_post(post_id: int) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()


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
    db.commit()
    assert cur.lastrowid is not None
    return cur.lastrowid


def api_error(code: str, message: str, status: int) -> ResponseReturnValue:
    return jsonify({"error": {"code": code, "message": message}}), status


def create_app(db_path: str | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DATABASE"] = db_path or "board.db"
    with closing(sqlite3.connect(app.config["DATABASE"])) as conn:
        conn.executescript(SCHEMA)
    app.teardown_appcontext(close_db)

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
        return render_template("detail.html", post=post_detail(row))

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

    return app
