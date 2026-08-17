"""Container probing with ffprobe.

``ffprobe`` reads only the container header and index — never the full file —
which keeps the operation cheap even on multi-terabyte libraries. Results are
stored per stream in :class:`MediaStream` and skipped on re-runs while
``size``/``mtime`` are unchanged.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from sqlalchemy import Engine, delete, insert, select, update

from pymediafix.db.database import session_scope
from pymediafix.db.models import Library, MediaFile, MediaStream, utcnow
from pymediafix.jobs.base import Cancellation, CancelledError
from pymediafix.utils.tools import Tool, require_tool

# Cap how much of the container ffprobe reads while probing streams.
ANALYZE_DURATION = "50M"
PROBE_SIZE = "25M"

ErrorHandler = Callable[[str, Exception], None]
ProgressHandler = Callable[[int, int, int], None]


@dataclass
class ProbeStats:
    total: int = 0
    probed: int = 0
    skipped: int = 0
    errors: int = 0
    cancelled: bool = False
    duration: float = 0.0
    errors_details: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class ProbeError(Exception):
    path: str
    message: str

    def __str__(self) -> str:
        return self.message


def _run_ffprobe(path: str, tool: Tool) -> dict[str, Any]:
    """Run ffprobe on *path* and return the parsed JSON."""
    cmd = [
        tool.path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        "-analyzeduration",
        ANALYZE_DURATION,
        "-probesize",
        PROBE_SIZE,
        path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProbeError(path, str(exc)) from exc
    if proc.returncode != 0:
        raise ProbeError(path, (proc.stderr or "").strip() or f"ffprobe exit {proc.returncode}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError(path, f"invalid ffprobe output: {exc}") from exc
    return cast(dict[str, Any], data)


def _int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _bool(value: object) -> bool:
    return bool(value)


def _stream_row(stream: dict[str, Any], media_file_id: int) -> dict[str, Any]:
    """Map one ffprobe stream dict onto MediaStream columns."""
    tags = stream.get("tags") or {}
    disposition = stream.get("disposition") or {}
    return {
        "media_file_id": media_file_id,
        "stream_index": _int(stream.get("index")) or 0,
        "stream_type": stream.get("codec_type") or "unknown",
        "codec": stream.get("codec_name"),
        "codec_long_name": stream.get("codec_long_name"),
        "language": tags.get("language"),
        "title": tags.get("title"),
        "channels": _int(stream.get("channels")),
        "channel_layout": stream.get("channel_layout"),
        "sample_rate": _int(stream.get("sample_rate")),
        "width": _int(stream.get("width")),
        "height": _int(stream.get("height")),
        "default": _bool(disposition.get("default")),
        "forced": _bool(disposition.get("forced")),
    }


def probe_file(path: str, media_file_id: int) -> list[dict[str, Any]]:
    """Probe *path* and return MediaStream row dicts (empty on no streams)."""
    tool = require_tool("ffprobe")
    data = _run_ffprobe(path, tool)
    return [_stream_row(s, media_file_id) for s in data.get("streams", [])]


def _files_to_probe(engine: Engine, library: Library, *, force: bool) -> list[MediaFile]:
    with session_scope(engine) as session:
        stmt = select(MediaFile).where(
            MediaFile.library_id == library.id, MediaFile.status == "present"
        )
        if not force:
            stmt = stmt.where(MediaFile.last_probed_at.is_(None))
        return list(session.execute(stmt).scalars())


def probe_library(
    engine: Engine,
    library: Library,
    *,
    jobs: int = 4,
    force: bool = False,
    cancel: Cancellation | None = None,
    on_error: ErrorHandler | None = None,
    on_progress: ProgressHandler | None = None,
) -> ProbeStats:
    """Probe all present files of *library*, skipping already-probed ones.

    Streams are replaced wholesale per file (delete + insert) so re-probing
    with ``--force`` always reflects the current container.
    """
    cancel = cancel or Cancellation()
    stats = ProbeStats()
    started = time.monotonic()
    collected: list[tuple[str, str]] = []

    files = _files_to_probe(engine, library, force=force)
    stats.total = len(files)
    if on_progress is not None:
        on_progress(0, 0, len(files))

    lock = threading.Lock()
    counter = [0]

    def handler(path: str, exc: Exception) -> None:
        collected.append((path, str(exc)))
        if on_error is not None:
            on_error(path, exc)

    def work(mf: MediaFile) -> None:
        cancel.check()
        try:
            rows = probe_file(mf.path, mf.id)
            with engine.begin() as conn:
                conn.execute(delete(MediaStream).where(MediaStream.media_file_id == mf.id))
                if rows:
                    conn.execute(insert(MediaStream), rows)
                conn.execute(
                    update(MediaFile).where(MediaFile.id == mf.id).values(last_probed_at=utcnow())
                )
        except (ProbeError, OSError) as exc:
            handler(mf.path, exc)
        finally:
            with lock:
                counter[0] += 1
            if on_progress is not None:
                with lock:
                    done = counter[0]
                on_progress(done, done, len(files))

    try:
        _run_workers(files, work, jobs=jobs, cancel=cancel)
    except CancelledError:
        stats.cancelled = True

    stats.probed = len(files) - len(collected)
    stats.skipped = len(files) - (counter[0] if stats.cancelled else len(files))
    stats.errors = len(collected)
    stats.errors_details = collected
    stats.duration = time.monotonic() - started
    return stats


def _run_workers(
    files: list[MediaFile],
    work: Callable[[MediaFile], None],
    *,
    jobs: int,
    cancel: Cancellation,
) -> None:
    """Run *work* over *files* with a thread pool, checking cancellation."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    if not files:
        return
    if jobs > 1:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [pool.submit(work, mf) for mf in files]
            for future in as_completed(futures):
                future.result()
    else:
        for mf in files:
            cancel.check()
            work(mf)
