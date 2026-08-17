"""Tests for the ffprobe probing module (ffprobe is mocked)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import Engine, select

from conftest import add_library, scan  # type: ignore[import-not-found]
from pymediafix.db.database import session_scope
from pymediafix.db.models import MediaFile, MediaStream
from pymediafix.probe.probe import probe_file, probe_library
from pymediafix.utils.tools import Tool

SAMPLE_JSON = {
    "streams": [
        {
            "index": 0,
            "codec_name": "h264",
            "codec_long_name": "H.264 / AVC",
            "codec_type": "video",
            "width": 1920,
            "height": 1080,
        },
        {
            "index": 1,
            "codec_name": "ac3",
            "codec_long_name": "AC-3",
            "codec_type": "audio",
            "channels": 2,
            "channel_layout": "stereo",
            "sample_rate": "48000",
            "tags": {"language": "eng"},
            "disposition": {"default": 1, "forced": 0},
        },
        {
            "index": 2,
            "codec_name": "ac3",
            "codec_long_name": "AC-3",
            "codec_type": "audio",
            "channels": 6,
            "channel_layout": "5.1",
            "sample_rate": "48000",
            "tags": {"language": "spa"},
            "disposition": {"default": 0, "forced": 0},
        },
    ],
    "format": {"duration": "2700.0", "size": "1234"},
}


class _FakeProc:
    returncode = 0
    stdout = json.dumps(SAMPLE_JSON)
    stderr = ""


def _fake_run(*_args, **_kwargs):
    return _FakeProc()


@pytest.fixture
def probed_library(db_engine: Engine, media_root: Path):
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)
    return library


def test_probe_file_parses_streams() -> None:
    with patch("pymediafix.probe.probe.subprocess.run", side_effect=_fake_run):
        with patch(
            "pymediafix.probe.probe.require_tool",
            return_value=Tool("ffprobe", "/usr/bin/ffprobe"),
        ):
            rows = probe_file("/tmp/fake.mkv", media_file_id=7)

    assert len(rows) == 3
    audio = [r for r in rows if r["stream_type"] == "audio"]
    assert len(audio) == 2
    assert audio[0]["channels"] == 2
    assert audio[0]["language"] == "eng"
    assert audio[0]["default"] is True
    assert audio[1]["channels"] == 6
    assert audio[1]["default"] is False
    video = [r for r in rows if r["stream_type"] == "video"]
    assert video[0]["width"] == 1920
    assert video[0]["height"] == 1080


def test_probe_library_stores_streams_and_marks_probed(
    db_engine: Engine, media_root: Path
) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    with patch("pymediafix.probe.probe.subprocess.run", side_effect=_fake_run):
        with patch(
            "pymediafix.probe.probe.require_tool",
            return_value=Tool("ffprobe", "/usr/bin/ffprobe"),
        ):
            stats = probe_library(db_engine, library)

    assert stats.total == 4
    assert stats.probed == 4
    assert stats.errors == 0

    with session_scope(db_engine) as session:
        files = session.execute(
            select(MediaFile).where(MediaFile.library_id == library.id)
        ).scalars()
        assert all(f.last_probed_at is not None for f in files)
        streams = session.execute(select(MediaStream)).scalars()
        assert len(list(streams)) == 4 * 3


def test_probe_library_skips_already_probed(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)
    with patch("pymediafix.probe.probe.subprocess.run", side_effect=_fake_run):
        with patch(
            "pymediafix.probe.probe.require_tool",
            return_value=Tool("ffprobe", "/usr/bin/ffprobe"),
        ):
            probe_library(db_engine, library)
            second = probe_library(db_engine, library)

    assert second.total == 0
    assert second.probed == 0


def test_probe_error_is_recorded(db_engine: Engine, media_root: Path) -> None:
    library = add_library(db_engine, "shows", media_root / "Shows", "show")
    scan(db_engine, library)

    def failing_run(*_args, **_kwargs):
        class Proc:
            returncode = 1
            stdout = ""
            stderr = "no such file"

        return Proc()

    with patch("pymediafix.probe.probe.subprocess.run", side_effect=failing_run):
        with patch(
            "pymediafix.probe.probe.require_tool",
            return_value=Tool("ffprobe", "/usr/bin/ffprobe"),
        ):
            stats = probe_library(db_engine, library)

    assert stats.errors == 4
    assert stats.probed == 0
    assert len(stats.errors_details) == 4
