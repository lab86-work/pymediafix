"""Filesystem scanner.

Walks a library root, discovers media files and incrementally upserts them into
the database. Unchanged files (same size and mtime) are skipped, changed files
are updated, and files that disappeared are marked ``missing`` (kept so future
rename detection can match old paths).

Besides videos, the walker also records Jellyfin-style metadata sidecars:
``.nfo`` and image files that share a video's basename are attached to the video
row; ``tvshow.nfo``/``poster``/``fanart`` in show folders and
``season.nfo``/``poster`` in ``Season XX`` folders populate :class:`FolderMetadata`.
Each video also gets a ``layout_status`` flag reporting whether it sits at the
canonical ``RootFolder/ShowName/Season/<file>`` location.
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
from pathlib import Path, PurePosixPath

from sqlalchemy import Engine, bindparam, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from pymediafix.db.models import FolderMetadata, Library, MediaFile, utcnow
from pymediafix.jobs.base import Cancellation, CancelledError
from pymediafix.utils.paths import (
    is_image_file,
    is_nfo_file,
    is_skipped_dir,
    is_skipped_file,
    is_video_file,
    suffix_of,
)

ErrorHandler = Callable[[str, Exception], None]
ProgressHandler = Callable[[str, int, int | None], None]

BATCH_SIZE = 2000

FolderLevel = str  # "show" | "season"


@dataclass
class FileEntry:
    kind: str  # "video" | "nfo" | "image"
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


def _classify(name: str) -> str | None:
    """Return the entry kind for *name* (video/nfo/image) or None to skip."""
    if is_video_file(name):
        return "video"
    if is_nfo_file(name):
        return "nfo"
    if is_image_file(name):
        return "image"
    return None


def _walk_subtree(
    top_entry: os.DirEntry[str],
    *,
    cancel: Cancellation,
    on_error: ErrorHandler,
    on_found: Callable[[], None],
) -> list[FileEntry]:
    """Recursively collect media and metadata files under *top_entry* (DFS)."""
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
                        kind = _classify(name)
                        if child.is_dir(follow_symlinks=True):
                            if is_skipped_dir(name):
                                continue
                            stack.append((child, _join_rel(rel_dir, name)))
                        elif child.is_file(follow_symlinks=True) and kind is not None:
                            st = child.stat(follow_symlinks=True)
                            found.append(
                                FileEntry(
                                    kind=kind,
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
    """Recursively list all media and metadata files under *root*.

    Top-level directories are split across *workers* threads; ``os.scandir`` /
    ``stat`` release the GIL, so this parallelises well on network storage.
    """
    with os.scandir(root) as it:
        top_entries = [e for e in it if not is_skipped_file(e.name)]

    dirs = [e for e in top_entries if e.is_dir(follow_symlinks=True) and not is_skipped_dir(e.name)]
    root_files = [
        e for e in top_entries if e.is_file(follow_symlinks=True) and _classify(e.name) is not None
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
        kind = _classify(e.name)
        assert kind is not None
        root_entries.append(
            FileEntry(
                kind=kind,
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


@dataclass
class FolderEntry:
    """NFO / artwork info for a show or season folder."""

    level: str  # "show" | "season"
    rel_path: str
    name: str
    nfo_path: str | None = None
    image_path: str | None = None
    image_path_extra: str | None = None


def layout_status_of(media_type: str, parent_dir: str) -> str:
    """Classify a video's location as standard or non-standard.

    Shows expect ``RootFolder/ShowName/SeasonXX/<file>`` (2 path components);
    movies expect ``RootFolder/<file>`` or ``RootFolder/MovieName/<file>``.
    """
    depth = len(parent_dir.split("/")) if parent_dir else 0
    if media_type == "show":
        return "standard" if depth == 2 else "non-standard"
    return "standard" if depth <= 1 else "non-standard"


def _folder_role(media_type: str, parent_dir: str) -> str | None:
    """Return "show"/"season" for a show library folder, else None."""
    if media_type != "show" or not parent_dir:
        return None
    depth = len(parent_dir.split("/"))
    if depth == 1:
        return "show"
    if depth == 2:
        return "season"
    return None


def _folder_role_of_path(media_type: str, parent_dir: str, filename: str) -> str | None:
    """Role of the folder a metadata file lives in, by its filename rules."""
    role = _folder_role(media_type, parent_dir)
    if role is None:
        return None
    lower = filename.lower()
    if role == "show":
        if (
            lower.startswith("tvshow.")
            or lower.startswith("poster.")
            or lower.startswith("fanart.")
        ):
            return role
    else:
        if (
            lower.startswith("season.")
            or lower.startswith("poster.")
            or lower.startswith("fanart.")
        ):
            return role
    return None


def _metadata_field(role: str, filename: str) -> str | None:
    """Which folder-metadata field a file maps to (nfo/image/image_extra)."""
    lower = filename.lower()
    if role == "show":
        if lower.startswith("tvshow."):
            return "nfo"
    else:
        if lower.startswith("season."):
            return "nfo"
    if lower.startswith("poster."):
        return "image"
    if lower.startswith("fanart."):
        return "image_extra"
    return None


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

    videos = [e for e in entries if e.kind == "video"]
    metadata = [e for e in entries if e.kind in ("nfo", "image")]
    stats.discovered = len(videos)
    cancel.check()

    video_sidecars = _sidecar_map(metadata)

    existing_map: dict[str, tuple[int, int, int, str, str | None, str | None, str]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                MediaFile.id,
                MediaFile.rel_path,
                MediaFile.size,
                MediaFile.mtime,
                MediaFile.status,
                MediaFile.nfo_path,
                MediaFile.image_path,
                MediaFile.layout_status,
            ).where(MediaFile.library_id == library.id)
        )
        for row in rows:
            existing_map[row.rel_path] = (
                row.id,
                row.size,
                row.mtime,
                row.status,
                row.nfo_path,
                row.image_path,
                row.layout_status,
            )

    if on_progress is not None:
        on_progress("db", 0, len(videos))

    inserts: list[dict[str, object]] = []
    updates: list[dict[str, object]] = []
    seen: set[str] = set()
    processed = 0

    for processed, entry in enumerate(videos, start=1):
        layout = layout_status_of(library.media_type, entry.parent_dir)
        nfo_path, image_path = video_sidecars.get(
            (entry.parent_dir, PurePosixPath(entry.filename).stem), (None, None)
        )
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
                    "nfo_path": nfo_path,
                    "image_path": image_path,
                    "layout_status": layout,
                }
            )
        elif (
            force
            or existing[3] != "present"
            or existing[1] != entry.size
            or existing[2] != entry.mtime
            or existing[4] != nfo_path
            or existing[5] != image_path
            or existing[6] != layout
        ):
            updates.append(
                {
                    "b_id": existing[0],
                    "path": entry.path,
                    "parent_dir": entry.parent_dir,
                    "filename": entry.filename,
                    "extension": entry.extension,
                    "size": entry.size,
                    "mtime": entry.mtime,
                    "status": "present",
                    "nfo_path": nfo_path,
                    "image_path": image_path,
                    "layout_status": layout,
                    "last_seen_at": utcnow(),
                    "updated_at": utcnow(),
                }
            )
        else:
            stats.unchanged += 1
        seen.add(entry.rel_path)
        if on_progress is not None and processed % 500 == 0:
            on_progress("db", processed, len(videos))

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
        for rel, (row_id, _s, _m, status, _n, _i, _l) in existing_map.items()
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

    _sync_folder_metadata(engine, library, videos, metadata)

    if on_progress is not None:
        on_progress("db", len(videos), len(videos))

    stats.errors = len(collected)
    stats.errors_details = collected
    stats.duration = time.monotonic() - started
    return stats


def _sidecar_map(
    metadata: list[FileEntry],
) -> dict[tuple[str, str], tuple[str | None, str | None]]:
    """Map a (parent_dir, stem) to its (nfo_path, image_path) sidecar files.

    A sidecar must share the video's basename and live in the same folder,
    e.g. ``Breaking.Bad.S01E01.mkv`` -> ``Breaking.Bad.S01E01.nfo`` +
    ``Breaking.Bad.S01E01.jpg``.
    """
    by_dir_stem: dict[tuple[str, str], list[str]] = {}
    for m in metadata:
        stem = PurePosixPath(m.filename).stem
        by_dir_stem.setdefault((m.parent_dir, stem), []).append(m.rel_path)

    result: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    for (parent_dir, stem), rels in by_dir_stem.items():
        nfo = next((r for r in rels if suffix_of(r) == ".nfo"), None)
        image = next((r for r in rels if suffix_of(r) != ".nfo"), None)
        result[(parent_dir, stem)] = (nfo, image)
    return result


def _build_folder_entries(
    media_type: str, videos: list[FileEntry], metadata: list[FileEntry]
) -> list[FolderEntry]:
    """Derive show/season folder rows from videos and their metadata files."""
    folders: dict[tuple[str, str], FolderEntry] = {}

    def ensure(role: str, rel_dir: str) -> FolderEntry:
        key = (role, rel_dir)
        if key not in folders:
            folders[key] = FolderEntry(
                level=role,
                rel_path=rel_dir,
                name=rel_dir.split("/")[-1] if rel_dir else rel_dir,
            )
        return folders[key]

    for v in videos:
        role = _folder_role(media_type, v.parent_dir)
        if role is not None:
            ensure(role, v.parent_dir)
        # A season folder also implies its parent show folder.
        if role == "season":
            show_dir = v.parent_dir.split("/", 1)[0]
            ensure("show", show_dir)

    for m in metadata:
        role = _folder_role_of_path(media_type, m.parent_dir, m.filename)
        if role is None:
            continue
        entry = ensure(role, m.parent_dir)
        field = _metadata_field(role, m.filename)
        if field == "nfo":
            entry.nfo_path = m.rel_path
        elif field == "image":
            entry.image_path = m.rel_path
        elif field == "image_extra":
            entry.image_path_extra = m.rel_path

    return list(folders.values())


def _sync_folder_metadata(
    engine: Engine,
    library: Library,
    videos: list[FileEntry],
    metadata: list[FileEntry],
) -> None:
    """Insert/update/mark-missing FolderMetadata rows for a library."""
    folders = _build_folder_entries(library.media_type, videos, metadata)
    if not folders:
        return

    existing: dict[tuple[str, str], tuple[int, str | None, str | None, str | None, str]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                FolderMetadata.id,
                FolderMetadata.level,
                FolderMetadata.rel_path,
                FolderMetadata.nfo_path,
                FolderMetadata.image_path,
                FolderMetadata.image_path_extra,
                FolderMetadata.status,
            ).where(FolderMetadata.library_id == library.id)
        )
        for row in rows:
            existing[(row.level, row.rel_path)] = (
                row.id,
                row.nfo_path,
                row.image_path,
                row.image_path_extra,
                row.status,
            )

    seen: set[tuple[str, str]] = set()
    inserts: list[dict[str, object]] = []
    updates: list[dict[str, object]] = []
    for f in folders:
        key = (f.level, f.rel_path)
        seen.add(key)
        prev = existing.get(key)
        if prev is None:
            inserts.append(
                {
                    "library_id": library.id,
                    "level": f.level,
                    "rel_path": f.rel_path,
                    "name": f.name,
                    "nfo_path": f.nfo_path,
                    "image_path": f.image_path,
                    "image_path_extra": f.image_path_extra,
                    "status": "present",
                }
            )
        elif (
            prev[4] != "present"
            or prev[1] != f.nfo_path
            or prev[2] != f.image_path
            or prev[3] != f.image_path_extra
        ):
            updates.append(
                {
                    "b_id": prev[0],
                    "nfo_path": f.nfo_path,
                    "image_path": f.image_path,
                    "image_path_extra": f.image_path_extra,
                    "status": "present",
                    "last_seen_at": utcnow(),
                    "updated_at": utcnow(),
                }
            )

    if inserts:
        base = sqlite_insert(FolderMetadata)
        stmt = base.on_conflict_do_update(
            index_elements=[
                FolderMetadata.library_id,
                FolderMetadata.level,
                FolderMetadata.rel_path,
            ],
            set_={
                "name": base.excluded.name,
                "nfo_path": base.excluded.nfo_path,
                "image_path": base.excluded.image_path,
                "image_path_extra": base.excluded.image_path_extra,
                "status": base.excluded.status,
                "last_seen_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
        with engine.begin() as conn:
            for i in range(0, len(inserts), BATCH_SIZE):
                conn.execute(stmt, inserts[i : i + BATCH_SIZE])

    if updates:
        upd_stmt = (
            update(FolderMetadata)
            .where(FolderMetadata.id == bindparam("b_id"))
            .values(
                nfo_path=bindparam("nfo_path"),
                image_path=bindparam("image_path"),
                image_path_extra=bindparam("image_path_extra"),
                status=bindparam("status"),
                last_seen_at=bindparam("last_seen_at"),
                updated_at=bindparam("updated_at"),
            )
        )
        with engine.begin() as conn:
            for i in range(0, len(updates), BATCH_SIZE):
                conn.execute(upd_stmt, updates[i : i + BATCH_SIZE])

    missing_ids = [
        row_id
        for key, (row_id, _n, _i, _x, status) in existing.items()
        if status == "present" and key not in seen
    ]
    if missing_ids:
        with engine.begin() as conn:
            conn.execute(
                update(FolderMetadata)
                .where(FolderMetadata.id.in_(missing_ids), FolderMetadata.status == "present")
                .values(status="missing")
            )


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
            "nfo_path": base.excluded.nfo_path,
            "image_path": base.excluded.image_path,
            "layout_status": base.excluded.layout_status,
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
        .where(MediaFile.id == bindparam("b_id"))
        .values(
            path=bindparam("path"),
            parent_dir=bindparam("parent_dir"),
            filename=bindparam("filename"),
            extension=bindparam("extension"),
            size=bindparam("size"),
            mtime=bindparam("mtime"),
            status=bindparam("status"),
            nfo_path=bindparam("nfo_path"),
            image_path=bindparam("image_path"),
            layout_status=bindparam("layout_status"),
            last_seen_at=bindparam("last_seen_at"),
            updated_at=bindparam("updated_at"),
        )
    )
    with engine.begin() as conn:
        for i in range(0, len(updates), BATCH_SIZE):
            conn.execute(stmt, updates[i : i + BATCH_SIZE])
    stats.updated = len(updates)
