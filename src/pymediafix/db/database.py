"""SQLite connection management and schema bootstrap."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from pymediafix.db.models import Base


def _set_pragmas(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def create_engine_for(path: Path) -> Engine:
    """Create a SQLAlchemy engine tuned for fast local bulk reads/writes."""
    engine = create_engine(
        f"sqlite:///{path}",
        echo=False,
        future=True,
        poolclass=NullPool,
    )
    event.listen(engine, "connect", _set_pragmas)
    return engine


def init_db(path: Path) -> Engine:
    """Create the engine and the schema (idempotent)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine_for(path)
    Base.metadata.create_all(engine)
    return engine


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """Provide a transactional session scope."""
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
