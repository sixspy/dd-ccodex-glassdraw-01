"""gd_f01 红测共享夹具：每个测试使用独立临时 SQLite，绝不污染 data/*.db。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent


def db_count(db_path: str | Path, sql: str, params: tuple[Any, ...] = ()) -> int:
    con = sqlite3.connect(str(db_path))
    try:
        return int(con.execute(sql, params).fetchone()[0])
    finally:
        con.close()


def table_exists(db_path: str | Path, table: str) -> bool:
    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None
    finally:
        con.close()


@pytest.fixture()
def gd_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """把 backend.db.connection 的 DB_PATH 指到临时库并强制播种。"""
    db_path = tmp_path / "gd_f01.db"
    monkeypatch.setenv("GLASSDRAW_DB", str(db_path))

    import backend.config as config_mod
    import backend.db.connection as conn_mod

    monkeypatch.setattr(config_mod, "DB_PATH", str(db_path))
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))

    from backend.db.connection import init_database

    init_database(force_seed=True)
    return str(db_path)


@pytest.fixture()
def gd_app(gd_db: str):
    from backend.main import app

    return app


@pytest.fixture()
def gd_client(gd_app):
    from fastapi.testclient import TestClient

    with TestClient(gd_app) as client:
        yield client


def login_token(client, username: str = "op01", password: str = "op01") -> str:
    resp = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
