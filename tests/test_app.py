from pathlib import Path

from app import create_app


def test_app_boots_and_responds(tmp_path: Path) -> None:
    app = create_app(str(tmp_path / "test.db"))
    client = app.test_client()

    response = client.get("/no-such-page")

    assert response.status_code == 404
    assert app.config["DATABASE"] == str(tmp_path / "test.db")
