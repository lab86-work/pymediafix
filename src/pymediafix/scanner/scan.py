"""Filesystem scanner.

Walks a library root, discovers media files and incrementally upserts them into
the database. Unchanged files (same size and mtime) are skipped, changed files
are updated, and files that disappeared are marked ``missing`` (kept so future
rename detection can match old paths).
"""

from __future__ import annotations

import math
import os
import posixpath
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine, bindparam, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from pymediafix.db.models import Library, MediaFile, utcnow
from pymediafix.jobs.base import Cancellation, CancelledError
from pymediafix.utils.paths import is_skipped_dir, is_skipped_file, is_video_file, suffix_of

ErrorHandler = Callable[[str, Exception], None]
ProgressHandler = Callable[[str, int, int | None], None]

BATCH_SIZE = 2000


@dataclass
class FileEntry:
    path: str
    rel_path: str
    parent_dir: str
    filename: str
    extension: str
    size: int
    mtime: int


@dataclass
class ScanStats:
    discovered: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    missing: int = 0
    errors: int = 0
    cancelled: bool = False
    duration: float = 0.0
    errors_details: list[tuple[str, str]] = field(default_factory=list)


def _join_rel(dir_rel: str, name: str) -> str:
    return posixpath.join(dir_rel, name) if dir_rel else name


def _walk_subtree(
    top_entry: os.DirEntry[str],
    *,
    cancel: Cancellation,
    on_error: ErrorHandler,
    on_found: Callable[[], None],
) -> list[FileEntry]:
    """Recursively collect media files under *top_entry* (DFS)."""
    found: list[FileEntry] = []
    stack: list[tuple[os.DirEntry[str], str]] = [(top_entry, top_entry.name)]
    while stack:
        cancel.check()
        entry, rel_dir = stack.pop()
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
            with os.scandir(entry.path) as it:
                for child in it:
                    name = child.name
                    if is_skipped_file(name):
                        continue
                    try:
                        if child.is_dir(follow_symlinks=True):
                            if is_skipped_dir(name):
                                continue
                            stack.append((child, _join_rel(rel_dir, name)))
                        elif child.is_file(follow_symlinks=True) and is_video_file(name):
                            st = child.stat(follow_symlinks=True)
                            found.append(
                                FileEntry(
                                    path=child.path,
                                    rel_path=_join_rel(rel_dir, name),
                                    parent_dir=rel_dir,
                                    filename=name,
                                    extension=suffix_of(name),
                                    size=int(st.st_size),
                                    mtime=int(st.st_mtime),
                                )
                            )
                            on_found()
                    except OSError as exc:
                        on_error(child.path, exc)
        except OSError as exc:
            on_error(entry.path, exc)
    return found


def discover_files(
    root: Path,
    *,
    workers: int,
    cancel: Cancellation,
    on_error: ErrorHandler,
    on_progress: ProgressHandler | None = None,
) -> list[FileEntry]:
    """Recursively list all media files under *root*.

    Top-level directories are split across *workers* threads; ``os.scandir`` /
    ``stat`` release the GIL, so this parallelises well on network storage.
    """
    with os.scandir(root) as it:
        top_entries = [e for e in it if not is_skipped_file(e.name)]

    dirs = [e for e in top_entries if e.is_dir(follow_symlinks=True) and not is_skipped_dir(e.name)]
    root_files = [
        e for e in top_entries if e.is_file(follow_symlinks=True) and is_video_file(e.name)
    ]

    counter = [0]
    lock = threading.Lock()

    def on_found() -> None:
        if on_progress is None:
            return
        with lock:
            counter[0] += 1
            on_progress("walk", counter[0], None)

    root_entries: list[FileEntry] = []
    for e in root_files:
        st = e.stat(follow_symlinks=True)
        root_entries.append(
            FileEntry(
                path=e.path,
                rel_path=e.name,
                parent_dir="",
                filename=e.name,
                extension=suffix_of(e.name),
                size=int(st.st_size),
                mtime=int(st.st_mtime),
            )
        )
        on_found()

    walked: list[FileEntry] = []
    if dirs:
        chunk_size = max(1, math.ceil(len(dirs) / workers))
        chunks = [dirs[i : i + chunk_size] for i in range(0, len(dirs), chunk_size)]

        def worker(chunk: list[os.DirEntry[str]]) -> list[FileEntry]:
            local: list[FileEntry] = []
            for top in chunk:
                cancel.check()
                local.extend(
                    _walk_subtree(top, cancel=cancel, on_error=on_error, on_found=on_found)
                )
            return local

        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(worker, c) for c in chunks]
                for future in futures:
                    walked.extend(future.result())
        else:
            for chunk in chunks:
                walked.extend(worker(chunk))

    return root_entries + walked


def scan_library(
    engine: Engine,
    library: Library,
    *,
    workers: int = 4,
    force: bool = False,
    cancel: Cancellation | None = None,
    on_error: ErrorHandler | None = None,
    on_progress: ProgressHandler | None = None,
) -> ScanStats:
    """Scan a library root and sync its files into the database.

    The walk phase reports progress under the ``walk`` key (indeterminate
    total), the database phase under ``db`` (determinate total).
    """
    cancel = cancel or Cancellation()
    collected: list[tuple[str, str]] = []

    def collecting_handler(path: str, exc: Exception) -> None:
        collected.append((path, str(exc)))
        if on_error is not None:
            on_error(path, exc)

    on_error = collecting_handler
    stats = ScanStats()
    started = time.monotonic()

    try:
        entries = discover_files(
            Path(library.root_path),
            workers=workers,
            cancel=cancel,
            on_error=on_error,
            on_progress=on_progress,
        )
    except CancelledError:
        stats.cancelled = True
        stats.errors = len(collected)
        stats.errors_details = collected
        stats.duration = time.monotonic() - started
        return stats

    stats.discovered = len(entries)
    cancel.check()

    existing_map: dict[str, tuple[int, int, int, str]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                MediaFile.id, MediaFile.rel_path, MediaFile.size, MediaFile.mtime, MediaFile.status
            ).where(MediaFile.library_id == library.id)
        )
        for row in rows:
            existing_map[row.rel_path] = (row.id, row.size, row.mtime, row.status)

    if on_progress is not None:
        on_progress("db", 0, len(entries))

    inserts: list[dict[str, object]] = []
    updates: list[dict[str, object]] = []
    seen: set[str] = set()
    processed = 0

    for processed, entry in enumerate(entries, start=1):
        existing = existing_map.get(entry.rel_path)
        if existing is None:
            inserts.append(
                {
                    "library_id": library.id,
                    "path": entry.path,
                    "rel_path": entry.rel_path,
                    "parent_dir": entry.parent_dir,
                    "filename": entry.filename,
                    "extension": entry.extension,
                    "size": entry.size,
                    "mtime": entry.mtime,
                    "status": "present",
                }
            )
        elif (
            force
            or existing[3] != "present"
            or existing[1] != entry.size
            or existing[2] != entry.mtime
        ):
            updates.append(
                {
                    "id": existing[0],
                    "path": entry.path,
                    "parent_dir": entry.parent_dir,
                    "filename": entry.filename,
                    "extension": entry.extension,
                    "size": entry.size,
                    "mtime": entry.mtime,
                    "status": "present",
                    "last_seen_at": utcnow(),
                    "updated_at": utcnow(),
                }
            )
        else:
            stats.unchanged += 1
        seen.add(entry.rel_path)
        if on_progress is not None and processed % 500 == 0:
            on_progress("db", processed, len(entries))

    if cancel.requested:
        stats.cancelled = True
        stats.errors = len(collected)
        stats.errors_details = collected
        stats.duration = time.monotonic() - started
        return stats

    _flush_inserts(engine, library, inserts, stats)
    _flush_updates(engine, updates, stats)

    missing_ids = [
        row_id
        for rel, (row_id, _s, _m, status) in existing_map.items()
        if status == "present" and rel not in seen
    ]
    if missing_ids:
        with engine.begin() as conn:
            conn.execute(
                update(MediaFile)
                .where(MediaFile.id.in_(missing_ids), MediaFile.status == "present")
                .values(status="missing")
            )
        stats.missing = len(missing_ids)

    if on_progress is not None:
        on_progress("db", len(entries), len(entries))

    stats.errors = len(collected)
    stats.errors_details = collected
    stats.duration = time.monotonic() - started
    return stats


def _flush_inserts(
    engine: Engine, library: Library, inserts: list[dict[str, object]], stats: ScanStats
) -> None:
    if not inserts:
        return
    base = sqlite_insert(MediaFile)
    stmt = base.on_conflict_do_update(
        index_elements=[MediaFile.library_id, MediaFile.rel_path],
        set_={
            "path": base.excluded.path,
            "parent_dir": base.excluded.parent_dir,
            "filename": base.excluded.filename,
            "extension": base.excluded.extension,
            "size": base.excluded.size,
            "mtime": base.excluded.mtime,
            "status": base.excluded.status,
            "last_seen_at": utcnow(),
            "updated_at": utcnow(),
        },
    )
    with engine.begin() as conn:
        for i in range(0, len(inserts), BATCH_SIZE):
            conn.execute(stmt, inserts[i : i + BATCH_SIZE])
    stats.inserted = len(inserts)


def _flush_updates(engine: Engine, updates: list[dict[str, object]], stats: ScanStats) -> None:
    if not updates:
        return
    stmt = (
        update(MediaFile)
        .where(MediaFile.id == bindparam("id"))
        .values(
            path=bindparam("path"),
            parent_dir=bindparam("parent_dir"),
            filename=bindparam("filename"),
            extension=bindparam("extension"),
            size=bindparam("size"),
            mtime=bindparam("mtime"),
            status=bindparam("status"),
            last_seen_at=bindparam("last_seen_at"),
            updated_at=bindparam("updated_at"),
        )
    )
    with engine.begin() as conn:
        for i in range(0, len(updates), BATCH_SIZE):
            conn.execute(stmt, updates[i : i + BATCH_SIZE])
    stats.updated = len(updates)
