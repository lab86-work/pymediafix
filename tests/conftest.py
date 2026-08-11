"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from pymediafix.db.database import init_db
from pymediafix.db.models import Library, MediaFile
from pymediafix.scanner.scan import scan_library


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    return init_db(tmp_path / "test.db")


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    shows = root / "Shows"
    movies = root / "Movies"

    (shows / "Breaking Bad" / "Season 01").mkdir(parents=True)
    (shows / "Breaking Bad" / "Season 02").mkdir(parents=True)
    (shows / "Futurama").mkdir(parents=True)
    (movies / "Inception (2010)").mkdir(parents=True)

    (shows / "Breaking Bad" / "Season 01" / "Breaking.Bad.S01E01.mkv").touch()
    (shows / "Breaking Bad" / "Season 01" / "Breaking.Bad.S01E02.1080p.mkv").touch()
    (shows / "Breaking Bad" / "Season 02" / "Breaking.Bad.S02E01.mkv").touch()
    (shows / "Futurama" / "S01E01.mkv").touch()
    (movies / "Inception (2010)" / "Inception (2010).mp4").touch()
    (movies / "FlatMovie.2021.mkv").touch()

    (root / ".hidden" / "junk").mkdir(parents=True)
    (root / ".hidden" / "junk" / "secret.mkv").touch()
    (shows / "@eaDir").mkdir()
    (shows / "@eaDir" / "junk.mkv").touch()
    return root


def add_library(db_engine: Engine, name: str, root: Path, media_type: str) -> Library:
    from pymediafix.db.database import session_scope

    with session_scope(db_engine) as session:
        library = Library(name=name, root_path=str(root), media_type=media_type)
        session.add(library)
        session.flush()
        return library


def scan(db_engine: Engine, library: Library, **kwargs) -> object:
    return scan_library(db_engine, library, **kwargs)


def rows_for(db_engine: Engine, library: Library) -> list[MediaFile]:
    from pymediafix.db.database import session_scope

    with session_scope(db_engine) as session:
        return list(
            session.execute(
                select(MediaFile).where(MediaFile.library_id == library.id)
            ).scalars()
        )
