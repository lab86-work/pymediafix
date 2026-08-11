"""Tests for path/file-type helpers."""

from __future__ import annotations

from pymediafix.utils.paths import is_skipped_dir, is_skipped_file, is_video_file, suffix_of


def test_is_video_file() -> None:
    assert is_video_file("Show.S01E01.mkv")
    assert is_video_file("movie.MP4")
    assert is_video_file("clip.webm")
    assert not is_video_file("subtitle.srt")
    assert not is_video_file("movie.txt")
    assert not is_video_file("README")


def test_suffix_of() -> None:
    assert suffix_of("Show.S01E01.mkv") == ".mkv"
    assert suffix_of("UP.PER.MP4") == ".mp4"
    assert suffix_of("noext") == ""


def test_is_skipped_dir() -> None:
    assert is_skipped_dir(".hidden")
    assert is_skipped_dir("@eaDir")
    assert is_skipped_dir("#recycle")
    assert is_skipped_dir("lost+found")
    assert not is_skipped_dir("Breaking Bad")
    assert not is_skipped_dir("Season 01")


def test_is_skipped_file() -> None:
    assert is_skipped_file(".DS_Store")
    assert not is_skipped_file("Show.S01E01.mkv")
