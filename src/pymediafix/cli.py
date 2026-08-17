"""pymediafix command line interface.

Status and progress output goes to stderr so that data commands (e.g. ``files
list --json``) can pipe clean output on stdout.
"""

from __future__ import annotations

import json
import signal
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import typer
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table
from sqlalchemy import Engine, Select, func, select

from pymediafix import __version__
from pymediafix.config import config_dir, data_dir, db_path, ensure_dirs
from pymediafix.db.database import init_db, session_scope
from pymediafix.db.models import FolderMetadata, Library, MediaFile, MediaStream, media_type_of
from pymediafix.jobs.base import Cancellation
from pymediafix.probe.probe import ProbeStats, probe_library
from pymediafix.probe.recommend import (
    DEFAULT_PREFERRED_LANGUAGES,
    change_style,
    recommend_default_audio,
)
from pymediafix.scanner.scan import ScanStats, scan_library
from pymediafix.utils.logging import CONSOLE, error_log_path, setup_logging, write_error_log
from pymediafix.utils.tools import find_tool

app = typer.Typer(no_args_is_help=True, add_completion=False, invoke_without_command=True)
library_app = typer.Typer(help="Manage media libraries (a folder of movies or shows).")
files_app = typer.Typer(help="Inspect files stored in the database.")
app.add_typer(library_app, name="library")
app.add_typer(files_app, name="files")


def _engine(ctx: typer.Context) -> Engine:
    return cast(Engine, ctx.obj["engine"])


@app.callback()
def main(
    ctx: typer.Context,
    db: Path | None = typer.Option(None, "--db", help="SQLite database file path."),
    verbose: bool = typer.Option(False, "--verbose", help="Verbose logging."),
    version: bool = typer.Option(False, "--version", help="Show version and exit."),
) -> None:
    """Media library manager for Jellyfin."""
    if version:
        CONSOLE.print(f"pymediafix {__version__}")
        raise typer.Exit()
    setup_logging(verbose)
    ensure_dirs()
    engine = init_db(db or db_path())
    ctx.obj = {"engine": engine, "db": db or db_path()}


def _get_library(engine: Engine, name: str) -> Library:
    with session_scope(engine) as session:
        library = session.execute(select(Library).where(Library.name == name)).scalar_one_or_none()
        if library is None:
            raise typer.BadParameter(f"unknown library {name!r}")
        return library


def _require_root(library: Library) -> None:
    if not Path(library.root_path).is_dir():
        raise typer.BadParameter(f"library root is not a directory: {library.root_path}")


def _parse_media_type(value: str) -> str:
    try:
        return media_type_of(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _format_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TiB"  # pragma: no cover - unreachable


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _check(value: str | None) -> str:
    """Render a check/cross marker for a sidecar path."""
    return "[green]yes[/]" if value else "[red]no[/]"


# --------------------------------------------------------------------------- #
# Library commands
# --------------------------------------------------------------------------- #


@library_app.command("add")
def library_add(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Unique library name."),
    path: Path = typer.Argument(..., help="Root folder with media files."),
    media_type: str = typer.Option(
        ..., "--type", help="Media type: 'movie' or 'show' (a folder must be one or the other)."
    ),
) -> None:
    """Register a new media library."""
    resolved = _parse_media_type(media_type)
    root = str(path.expanduser().resolve())
    if not path.is_dir():
        raise typer.BadParameter(f"path is not a directory: {path}")
    engine = _engine(ctx)
    with session_scope(engine) as session:
        exists = session.execute(
            select(Library).where((Library.name == name) | (Library.root_path == root))
        ).scalar_one_or_none()
        if exists is not None:
            raise typer.BadParameter(f"library {name!r} or path {root!r} already exists")
        session.add(Library(name=name, root_path=root, media_type=resolved))
    CONSOLE.print(f"[green]Added library[/] [bold]{name}[/] ({resolved}) -> {root}")


@library_app.command("list")
def library_list(ctx: typer.Context) -> None:
    """List all libraries with file counts."""
    engine = _engine(ctx)
    with session_scope(engine) as session:
        rows = session.execute(
            select(
                Library.id,
                Library.name,
                Library.media_type,
                Library.root_path,
                func.coalesce(
                    func.sum(func.iif(MediaFile.status == "present", 1, 0)),
                    0,
                ).label("present"),
                func.coalesce(
                    func.sum(func.iif(MediaFile.status == "missing", 1, 0)),
                    0,
                ).label("missing"),
            )
            .outerjoin(MediaFile, MediaFile.library_id == Library.id)
            .group_by(Library.id)
            .order_by(Library.name)
        ).all()
    table = Table("ID", "Name", "Type", "Files", "Missing", "Root path")
    for row in rows:
        table.add_row(
            str(row.id), row.name, row.media_type, str(row.present), str(row.missing), row.root_path
        )
    CONSOLE.print(table)


@library_app.command("remove")
def library_remove(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Library name."),
    yes: bool = typer.Option(False, "--yes", help="Skip confirmation."),
) -> None:
    """Remove a library and all its file records from the database."""
    engine = _engine(ctx)
    with session_scope(engine) as session:
        library = session.execute(select(Library).where(Library.name == name)).scalar_one_or_none()
        if library is None:
            raise typer.BadParameter(f"unknown library {name!r}")
        if not yes:
            count = session.execute(
                select(func.count())
                .select_from(MediaFile)
                .where(MediaFile.library_id == library.id)
            ).scalar_one()
            typer.confirm(
                f"Remove library {name!r} and {count} file records from the database?",
                abort=True,
            )
        session.delete(library)
    CONSOLE.print(f"[red]Removed library[/] {name}")


# --------------------------------------------------------------------------- #
# Scan / refresh
# --------------------------------------------------------------------------- #


def _install_cancel_handler(cancel: Cancellation) -> None:
    def handler(signum: int, frame: object) -> None:  # noqa: ARG001
        if cancel.requested:
            raise KeyboardInterrupt
        CONSOLE.print("[yellow]Cancelling... (press Ctrl+C again to abort)[/]")
        cancel.request()

    signal.signal(signal.SIGINT, handler)


def _run_scan(
    engine: Engine,
    library: Library,
    *,
    jobs: int,
    force: bool,
    no_progress: bool,
    cancel: Cancellation,
) -> ScanStats:
    if no_progress:
        return scan_library(
            engine,
            library,
            workers=jobs,
            force=force,
            cancel=cancel,
        )

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=28),
        TaskProgressColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=CONSOLE,
    )
    walk_task = progress.add_task("Walking files...", total=None)
    db_task = progress.add_task("Updating database...", total=None, visible=False)
    db_started = [False]

    def on_progress(phase: str, completed: int, total: int | None) -> None:
        if phase == "walk":
            progress.update(walk_task, completed=completed)
        else:
            if not db_started[0]:
                db_started[0] = True
                walk_completed = progress.tasks[walk_task].completed or 1
                progress.update(walk_task, total=walk_completed)
                progress.stop_task(walk_task)
                progress.start_task(db_task)
                progress.update(db_task, visible=True)
            progress.update(db_task, completed=completed, total=total or 0)

    with progress:
        _install_cancel_handler(cancel)
        try:
            stats = scan_library(
                engine,
                library,
                workers=jobs,
                force=force,
                cancel=cancel,
                on_progress=on_progress,
            )
        finally:
            progress.stop_task(walk_task)
            progress.stop_task(db_task)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
    return stats


def _report_scan(stats: ScanStats, library: Library) -> None:
    if stats.cancelled:
        CONSOLE.print(
            f"[yellow]Scan cancelled[/] after {_format_duration(stats.duration)} "
            f"({stats.discovered} files found). Partial results were saved."
        )
    else:
        CONSOLE.print(
            f"[green]Scan complete[/] in {_format_duration(stats.duration)}: "
            f"[bold]{stats.discovered}[/] files | "
            f"new {stats.inserted}, updated {stats.updated}, unchanged {stats.unchanged}, "
            f"missing {stats.missing} | {stats.errors} errors"
        )
    if stats.errors:
        log_path = error_log_path(library.name)
        write_error_log(log_path, stats.errors_details)
        CONSOLE.print(f"[red]{stats.errors} errors[/] logged to {log_path}")


@app.command()
def scan(
    ctx: typer.Context,
    library: str = typer.Argument(..., help="Library name."),
    jobs: int = typer.Option(4, "--jobs", min=1, max=64, help="Parallel directory walkers."),
    force: bool = typer.Option(
        False, "--force", help="Re-read every file, ignoring cached size/mtime."
    ),
    no_progress: bool = typer.Option(False, "--no-progress", help="Disable the progress bar."),
) -> None:
    """Incrementally scan a library and sync its files into the database."""
    lib = _get_library(_engine(ctx), library)
    _require_root(lib)
    cancel = Cancellation()
    stats = _run_scan(
        _engine(ctx), lib, jobs=jobs, force=force, no_progress=no_progress, cancel=cancel
    )
    _report_scan(stats, lib)


@app.command("refresh")
def refresh(
    ctx: typer.Context,
    library: str | None = typer.Argument(None, help="Library name (all libraries if omitted)."),
    jobs: int = typer.Option(4, "--jobs", min=1, max=64, help="Parallel directory walkers."),
) -> None:
    """Force a full re-read of one or all libraries."""
    engine = _engine(ctx)
    if library is not None:
        names = [library]
    else:
        with session_scope(engine) as session:
            names = list(session.execute(select(Library.name).order_by(Library.name)).scalars())
        if not names:
            CONSOLE.print("[yellow]No libraries registered.[/]")
            raise typer.Exit()
    for name in names:
        lib = _get_library(engine, name)
        CONSOLE.print(f"[bold]{name}:[/] refreshing")
        cancel = Cancellation()
        stats = _run_scan(engine, lib, jobs=jobs, force=True, no_progress=False, cancel=cancel)
        _report_scan(stats, lib)


@app.command()
def probe(
    ctx: typer.Context,
    library: str | None = typer.Argument(None, help="Library name (all libraries if omitted)."),
    jobs: int = typer.Option(4, "--jobs", min=1, max=64, help="Parallel ffprobe workers."),
    force: bool = typer.Option(False, "--force", help="Re-probe files even if already probed."),
    no_progress: bool = typer.Option(False, "--no-progress", help="Disable the progress bar."),
) -> None:
    """Probe containers (audio/video streams) with ffprobe and store the results."""
    if find_tool("ffprobe") is None:
        raise typer.BadParameter(
            "ffprobe is not installed. Install it, e.g. on Ubuntu: `sudo apt install ffmpeg`"
        )
    engine = _engine(ctx)
    if library is not None:
        names = [library]
    else:
        with session_scope(engine) as session:
            names = list(session.execute(select(Library.name).order_by(Library.name)).scalars())
        if not names:
            CONSOLE.print("[yellow]No libraries registered.[/]")
            raise typer.Exit()
    for name in names:
        lib = _get_library(engine, name)
        cancel = Cancellation()
        _install_cancel_handler(cancel)
        try:
            stats = _run_probe(
                engine, lib, jobs=jobs, force=force, no_progress=no_progress, cancel=cancel
            )
        finally:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
        _report_probe(stats, lib)


def _run_probe(
    engine: Engine,
    library: Library,
    *,
    jobs: int,
    force: bool,
    no_progress: bool,
    cancel: Cancellation,
) -> ProbeStats:
    if no_progress:
        return probe_library(engine, library, jobs=jobs, force=force, cancel=cancel)

    progress = Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=28),
        TaskProgressColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=CONSOLE,
    )
    task = progress.add_task("Probing streams...", total=None)

    def on_progress(_done: int, completed: int, total: int) -> None:
        progress.update(task, completed=completed, total=total)

    with progress:
        _install_cancel_handler(cancel)
        try:
            return probe_library(
                engine, library, jobs=jobs, force=force, cancel=cancel, on_progress=on_progress
            )
        finally:
            progress.stop_task(task)
            signal.signal(signal.SIGINT, signal.SIG_DFL)


def _report_probe(stats: ProbeStats, library: Library) -> None:
    if stats.cancelled:
        CONSOLE.print(
            f"[yellow]Probe cancelled[/] after {_format_duration(stats.duration)}: "
            f"[bold]{stats.probed}[/] probed, {stats.errors} errors"
        )
    else:
        CONSOLE.print(
            f"[green]Probe complete[/] in {_format_duration(stats.duration)}: "
            f"[bold]{stats.total}[/] files | "
            f"probed {stats.probed}, skipped {stats.skipped}, "
            f"{stats.errors} errors"
        )
    if stats.errors:
        log_path = error_log_path(library.name)
        write_error_log(log_path, stats.errors_details)
        CONSOLE.print(f"[red]{stats.errors} errors[/] logged to {log_path}")


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #


def _files_select(library: str | None, media_type: str | None) -> Select[tuple[MediaFile, str]]:
    stmt = select(MediaFile, Library.name).join(Library, MediaFile.library_id == Library.id)
    if library is not None:
        stmt = stmt.where(Library.name == library)
    if media_type is not None:
        stmt = stmt.where(Library.media_type == _parse_media_type(media_type))
    return stmt.order_by(Library.name, MediaFile.rel_path)


@files_app.command("list")
def files_list(
    ctx: typer.Context,
    library: str | None = typer.Option(None, "--library", help="Filter by library name."),
    media_type: str | None = typer.Option(None, "--type", help="Filter by media type."),
    missing: bool = typer.Option(
        False, "--missing", help="Only show files that are no longer on disk."
    ),
    non_standard: bool = typer.Option(
        False, "--non-standard", help="Only show files not at the canonical location."
    ),
    status: str | None = typer.Option(None, "--status", help="Filter by status: present|missing."),
    limit: int = typer.Option(100, "--limit", min=0, help="Max rows (0 = unlimited)."),
    as_json: bool = typer.Option(False, "--json", help="Output JSON to stdout."),
) -> None:
    """List scanned media files from the database."""
    engine = _engine(ctx)
    stmt = _files_select(library, media_type)
    if missing:
        stmt = stmt.where(MediaFile.status == "missing")
    elif status is not None:
        stmt = stmt.where(MediaFile.status == status)
    if non_standard:
        stmt = stmt.where(MediaFile.layout_status == "non-standard")
    if limit:
        stmt = stmt.limit(limit)
    with session_scope(engine) as session:
        rows = session.execute(stmt).all()

    if as_json:
        payload = [
            {
                "library": lib_name,
                "rel_path": mf.rel_path,
                "path": mf.path,
                "size": mf.size,
                "status": mf.status,
                "mtime": mf.mtime,
                "extension": mf.extension,
                "nfo_path": mf.nfo_path,
                "image_path": mf.image_path,
                "layout_status": mf.layout_status,
            }
            for mf, lib_name in rows
        ]
        print(json.dumps(payload, indent=2))
        return

    table = Table("Library", "Status", "Layout", "Size", "NFO", "IMG", "Relative path")
    for mf, lib_name in rows:
        table.add_row(
            lib_name,
            mf.status,
            mf.layout_status,
            _format_size(mf.size),
            _check(mf.nfo_path),
            _check(mf.image_path),
            mf.rel_path,
        )
    table.columns[-1].overflow = "fold"
    CONSOLE.print(table)
    CONSOLE.print(f"[dim]{len(rows)} row(s)[/]")


@dataclass
class _LibraryStats:
    media_type: str
    present: int = 0
    missing: int = 0
    size: int = 0


@files_app.command("stats")
def files_stats(
    ctx: typer.Context,
    library: str | None = typer.Option(None, "--library", help="Filter by library name."),
) -> None:
    """Show per-library file counts and total sizes."""
    engine = _engine(ctx)
    stmt = (
        select(
            Library.name,
            Library.media_type,
            MediaFile.status,
            func.count(MediaFile.id),
            func.coalesce(func.sum(MediaFile.size), 0),
        )
        .join(MediaFile, MediaFile.library_id == Library.id)
        .group_by(Library.id, MediaFile.status)
        .order_by(Library.name)
    )
    if library is not None:
        stmt = stmt.where(Library.name == library)
    with session_scope(engine) as session:
        rows = session.execute(stmt).all()

    totals: dict[str, _LibraryStats] = {}
    for name, mtype, status, count, total_size in rows:
        entry = totals.setdefault(name, _LibraryStats(media_type=mtype))
        if status == "present":
            entry.present = count
            entry.size = total_size
        else:
            entry.missing = count

    table = Table("Library", "Type", "Files", "Missing", "Size")
    for name, entry in totals.items():
        table.add_row(
            name,
            entry.media_type,
            str(entry.present),
            str(entry.missing),
            _format_size(entry.size),
        )
    CONSOLE.print(table)


# --------------------------------------------------------------------------- #
# Verify
# --------------------------------------------------------------------------- #


@app.command()
def verify(
    ctx: typer.Context,
    library: str | None = typer.Option(None, "--library", help="Library name (all if omitted)."),
    language: str | None = typer.Option(
        None,
        "--language",
        help="Preferred audio languages in order, comma-separated, "
        "e.g. 'spa-ES,spa-419,spa,eng'. Defaults to the built-in list.",
    ),
) -> None:
    """Check layout, nfo and artwork coverage; report problems."""
    engine = _engine(ctx)
    preferred = _parse_languages(language)
    stmt = select(Library).order_by(Library.name)
    if library is not None:
        stmt = stmt.where(Library.name == library)
    with session_scope(engine) as session:
        libraries = list(session.execute(stmt).scalars())
    if not libraries:
        CONSOLE.print("[yellow]No libraries registered.[/]")
        raise typer.Exit()

    for lib in libraries:
        _verify_library(engine, lib, preferred)


def _parse_languages(language: str | None) -> tuple[str, ...]:
    if language is None:
        return DEFAULT_PREFERRED_LANGUAGES
    langs = tuple(lang.strip() for lang in language.split(",") if lang.strip())
    if not langs:
        return DEFAULT_PREFERRED_LANGUAGES
    return langs


def _verify_library(engine: Engine, lib: Library, preferred: tuple[str, ...]) -> None:
    CONSOLE.print(f"[bold]{lib.name}:[/] ({lib.media_type})")
    with session_scope(engine) as session:
        files = list(
            session.execute(
                select(MediaFile).where(
                    MediaFile.library_id == lib.id, MediaFile.status == "present"
                )
            ).scalars()
        )
        bad_layout = [f for f in files if f.layout_status == "non-standard"]
        no_nfo = list(
            session.execute(
                select(MediaFile).where(
                    MediaFile.library_id == lib.id,
                    MediaFile.status == "present",
                    MediaFile.nfo_path.is_(None),
                )
            ).scalars()
        )
        no_image = list(
            session.execute(
                select(MediaFile).where(
                    MediaFile.library_id == lib.id,
                    MediaFile.status == "present",
                    MediaFile.image_path.is_(None),
                )
            ).scalars()
        )
        folders = session.execute(
            select(FolderMetadata).where(
                FolderMetadata.library_id == lib.id, FolderMetadata.status == "present"
            )
        ).scalars()
        folder_no_nfo = [fm for fm in folders if fm.nfo_path is None]
        folder_no_image = [fm for fm in folders if fm.image_path is None]

        stream_rows = session.execute(
            select(MediaStream)
            .join(MediaFile, MediaStream.media_file_id == MediaFile.id)
            .where(
                MediaFile.library_id == lib.id,
                MediaFile.status == "present",
                MediaFile.last_probed_at.is_not(None),
            )
        ).scalars()
        streams_by_file: dict[int, list[MediaStream]] = {}
        for stream in stream_rows:
            streams_by_file.setdefault(stream.media_file_id, []).append(stream)

        audio_issues: list[tuple[MediaFile, MediaStream | None, MediaStream | None, str]] = []
        for mf in files:
            streams = streams_by_file.get(mf.id, [])
            recommendation = recommend_default_audio(streams, preferred)
            if recommendation.needs_change:
                style = change_style(mf.extension)
                audio_issues.append(
                    (mf, recommendation.current_default, recommendation.recommended, style)
                )

    if bad_layout:
        CONSOLE.print(
            f"  [red]{len(bad_layout)} files[/] not at RootFolder/ShowName/Season/<file>:"
        )
        for f in bad_layout:
            CONSOLE.print(f"    {f.rel_path}")
    if no_nfo:
        CONSOLE.print(f"  [red]{len(no_nfo)} videos[/] missing an .nfo sidecar")
    if no_image:
        CONSOLE.print(f"  [red]{len(no_image)} videos[/] missing an image sidecar")
    if folder_no_nfo:
        CONSOLE.print(f"  [red]{len(folder_no_nfo)} show/season folders[/] missing an .nfo")
        for fm in folder_no_nfo:
            CONSOLE.print(f"    {fm.level} {fm.rel_path}")
    if folder_no_image:
        CONSOLE.print(f"  [red]{len(folder_no_image)} show/season folders[/] missing artwork")
        for fm in folder_no_image:
            CONSOLE.print(f"    {fm.level} {fm.rel_path}")
    if audio_issues:
        CONSOLE.print(
            f"  [yellow]{len(audio_issues)} files[/] with a non-ideal default audio track:"
        )
        for mf, current, recommended, style in audio_issues:
            cur = _stream_label(current) if current else "none"
            rec = _stream_label(recommended) if recommended else "none"
            method = {
                "in-place": "in-place (fast)",
                "remux": "remux (slow, needs --allow-remux)",
                "none": "not changeable",
            }[style]
            CONSOLE.print(f"    {mf.rel_path}: default {cur} -> {rec} ({method})")
    if not (bad_layout or no_nfo or no_image or folder_no_nfo or folder_no_image or audio_issues):
        CONSOLE.print("  [green]All good.[/]")


def _stream_label(stream: MediaStream) -> str:
    parts = []
    if stream.language:
        parts.append(stream.language)
    if stream.stream_type == "audio":
        layout = stream.channel_layout or f"{stream.channels}ch"
        parts.append(f"{stream.codec or '?'}/{layout}")
    else:
        parts.append(stream.codec or "?")
    return "#" + "/".join(parts)


# --------------------------------------------------------------------------- #
# Info
# --------------------------------------------------------------------------- #


@app.command()
def info(ctx: typer.Context) -> None:
    """Show paths and configuration summary."""
    table = Table("Key", "Value")
    table.add_row("Version", __version__)
    table.add_row("Database", str(ctx.obj["db"]))
    table.add_row("Config dir", str(config_dir()))
    table.add_row("Data dir", str(data_dir()))
    engine = _engine(ctx)
    with session_scope(engine) as session:
        count = session.execute(select(func.count()).select_from(Library)).scalar_one()
    table.add_row("Libraries", str(count))
    CONSOLE.print(table)


def _fmt_time(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%d %H:%M")
