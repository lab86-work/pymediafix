"""Tests for the filesystem scanner."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Engine, select

from conftest import add_library, rows_for, scan  # type: ignore[import-not-found]
from pymediafix.db.models import FolderMetadata, MediaFile
from pymediafix.jobs.base import Cancellation


def test_scan_discovers_all_media(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    stats = scan(db_engine, library)

    assert stats.discovered == 4
    assert stats.inserted == 4
    assert stats.errors == 0
    assert not stats.cancelled

    rel_paths = {row.rel_path for row in rows_for(db_engine, library)}
    assert rel_paths == {
        "Breaking Bad/Season 01/Breaking.Bad.S01E01.mkv",
        "Breaking Bad/Season 01/Breaking.Bad.S01E02.1080p.mkv",
        "Breaking Bad/Season 02/Breaking.Bad.S02E01.mkv",
        "Futurama/S01E01.mkv",
    }


def test_scan_skips_hidden_and_metadata_dirs(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "all", media_root, "show")
    stats = scan(db_engine, library)

    assert stats.discovered == 6  # @eaDir and .hidden junk excluded
    rel_paths = {row.rel_path for row in rows_for(db_engine, library)}
    assert not any(".hidden" in p or "@eaDir" in p for p in rel_paths)


def test_scan_is_incremental(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "movies", media_root / "Movies", "movie")
    scan(db_engine, library)

    second = scan(db_engine, library)
    assert second.inserted == 0
    assert second.updated == 0
    assert second.unchanged == 2
    assert second.missing == 0


def test_scan_detects_renames(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    old = media_root / "Shows" / "Futurama" / "S01E01.mkv"
    new = media_root / "Shows" / "Futurama" / "S01E01.720p.mkv"
    old.rename(new)

    stats = scan(db_engine, library)
    assert stats.inserted == 1
    assert stats.missing == 1
    statuses = {row.rel_path: row.status for row in rows_for(db_engine, library)}
    assert statuses["Futurama/S01E01.720p.mkv"] == "present"
    assert statuses["Futurama/S01E01.mkv"] == "missing"


def test_scan_detects_removed_files(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "movies", media_root / "Movies", "movie")
    scan(db_engine, library)

    (media_root / "Movies" / "FlatMovie.2021.mkv").unlink()
    stats = scan(db_engine, library)

    assert stats.missing == 1
    rows = rows_for(db_engine, library)
    assert any(row.rel_path == "FlatMovie.2021.mkv" and row.status == "missing" for row in rows)


def test_scan_can_be_cancelled(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    cancel = Cancellation()
    cancel.request()
    stats = scan(db_engine, library, cancel=cancel)
    assert stats.cancelled


def test_scan_reports_progress_phases(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    phases: list[tuple[str, int, int | None]] = []

    def on_progress(phase: str, completed: int, total: int | None) -> None:
        phases.append((phase, completed, total))

    scan(db_engine, library, on_progress=on_progress)

    assert any(p == "walk" for p, _, _ in phases)
    assert any(p == "db" for p, _, _ in phases)
    assert phases[-1][0] == "db"
    assert phases[-1][1] == phases[-1][2]


def _folder_rows(db_engine: Engine, library) -> list[FolderMetadata]:
    from pymediafix.db.database import session_scope

    with session_scope(db_engine) as session:
        return list(
            session.execute(
                select(FolderMetadata).where(FolderMetadata.library_id == library.id)
            ).scalars()
        )


def test_scan_attaches_video_sidecars(db_engine: Engine, media_root: Path) -> None:
    root = media_root / "Shows" / "Breaking Bad" / "Season 01"
    (root / "Breaking.Bad.S01E01.nfo").write_text("<episodedetails/>")
    (root / "Breaking.Bad.S01E01.jpg").touch()

    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    rows = rows_for(db_engine, library)
    ep = next(r for r in rows if r.rel_path == "Breaking Bad/Season 01/Breaking.Bad.S01E01.mkv")
    assert ep.nfo_path == "Breaking Bad/Season 01/Breaking.Bad.S01E01.nfo"
    assert ep.image_path == "Breaking Bad/Season 01/Breaking.Bad.S01E01.jpg"
    other = next(r for r in rows if r.rel_path.endswith("S01E02.1080p.mkv"))
    assert other.nfo_path is None
    assert other.image_path is None


def test_scan_records_folder_metadata(db_engine: Engine, media_root: Path) -> None:
    show = media_root / "Shows" / "Breaking Bad"
    season = show / "Season 01"
    (show / "tvshow.nfo").write_text("<tvshow/>")
    (show / "poster.jpg").touch()
    (show / "fanart.jpg").touch()
    (season / "season.nfo").write_text("<season/>")
    (season / "poster.jpg").touch()

    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    folders = {f.rel_path: f for f in _folder_rows(db_engine, library)}
    show_row = folders["Breaking Bad"]
    assert show_row.level == "show"
    assert show_row.nfo_path == "Breaking Bad/tvshow.nfo"
    assert show_row.image_path == "Breaking Bad/poster.jpg"
    assert show_row.image_path_extra == "Breaking Bad/fanart.jpg"

    season_row = folders["Breaking Bad/Season 01"]
    assert season_row.level == "season"
    assert season_row.nfo_path == "Breaking Bad/Season 01/season.nfo"
    assert season_row.image_path == "Breaking Bad/Season 01/poster.jpg"
    assert season_row.image_path_extra is None


def test_scan_flags_non_standard_layout(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    statuses = {row.rel_path: row.layout_status for row in rows_for(db_engine, library)}
    assert statuses["Breaking Bad/Season 01/Breaking.Bad.S01E01.mkv"] == "standard"
    # Episode sitting directly in the show folder (no season dir).
    assert statuses["Futurama/S01E01.mkv"] == "non-standard"


def test_scan_sidecar_changes_trigger_update(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    root = media_root / "Shows" / "Breaking Bad" / "Season 01"
    (root / "Breaking.Bad.S01E01.nfo").write_text("<episodedetails/>")
    second = scan(db_engine, library)

    assert second.updated == 1
    rows = rows_for(db_engine, library)
    ep = next(r for r in rows if r.rel_path == "Breaking Bad/Season 01/Breaking.Bad.S01E01.mkv")
    assert ep.nfo_path == "Breaking Bad/Season 01/Breaking.Bad.S01E01.nfo"
