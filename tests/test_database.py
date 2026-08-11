"""Tests for the database layer."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, inspect

from pymediafix.db.database import init_db


def test_init_db_creates_schema(tmp_path: Path) -> None:
    engine = init_db(tmp_path / "test.db")
    tables = set(inspect(engine).get_table_names())
    assert {"libraries", "media_files"} <= tables


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    init_db(tmp_path / "test.db")
    init_db(tmp_path / "test.db")  # must not raise


def test_engine_uses_wal_mode(tmp_path: Path) -> None:
    engine = init_db(tmp_path / "test.db")
    with engine.connect() as conn:
        mode = conn.exec_driver_sql("PRAGMA journal_mode").scalar_one()
        assert mode == "wal"
