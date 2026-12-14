from flask import Flask


def create_app(db_path: str | None = None) -> Flask:
    app = Flask(__name__)
    # ponytail: DB 연결과 스키마는 데이터 이슈에서 붙인다. 지금은 경로만 보관.
    app.config["DATABASE"] = db_path or "board.db"
    return app
