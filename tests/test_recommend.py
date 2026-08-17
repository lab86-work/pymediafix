"""Tests for default-audio recommendation (language-first rule)."""

from __future__ import annotations

from pymediafix.db.models import MediaStream
from pymediafix.probe.recommend import (
    DEFAULT_PREFERRED_LANGUAGES,
    change_style,
    pick_default_audio,
    recommend_default_audio,
)

ENGLISH_FIRST = ("eng", "und", "")


def _audio(index: int, *, language: str | None = None, channels: int = 2, default: bool = False) -> MediaStream:
    return MediaStream(
        media_file_id=1,
        stream_index=index,
        stream_type="audio",
        codec="ac3",
        channels=channels,
        channel_layout=f"{channels}.0" if channels else None,
        language=language,
        default=default,
    )


def test_pick_prefers_english_then_highest_channels() -> None:
    streams = [
        _audio(0, language="spa", channels=6),
        _audio(1, language="eng", channels=2),
        _audio(2, language="eng", channels=6),
    ]
    assert pick_default_audio(streams, ENGLISH_FIRST) is streams[2]


def test_pick_no_match_returns_none_even_with_channels() -> None:
    streams = [
        _audio(0, language="spa", channels=2),
        _audio(1, language="spa", channels=6),
        _audio(2, language="fra", channels=2),
    ]
    assert pick_default_audio(streams, ENGLISH_FIRST) is None


def test_pick_uses_unspecified_when_listed() -> None:
    streams = [
        _audio(0, language=None, channels=6),
        _audio(1, language=None, channels=2),
    ]
    assert pick_default_audio(streams, ENGLISH_FIRST) is streams[0]


def test_pick_returns_none_when_no_preferred_language_matches() -> None:
    streams = [
        _audio(0, language="fra", channels=6),
        _audio(1, language="deu", channels=2),
        _audio(2, language="zxx", channels=2),
    ]
    assert pick_default_audio(streams, ENGLISH_FIRST) is None


def test_recommend_no_change_when_no_preferred_language_matches() -> None:
    streams = [
        _audio(0, language="fra", channels=6, default=True),
        _audio(1, language="deu", channels=2, default=False),
    ]
    rec = recommend_default_audio(streams, ENGLISH_FIRST)
    assert rec.needs_change is False
    assert rec.recommended is None


def test_recommend_no_change_when_default_already_ideal() -> None:
    streams = [
        _audio(0, language="spa", channels=2, default=False),
        _audio(1, language="eng", channels=6, default=True),
    ]
    rec = recommend_default_audio(streams, ENGLISH_FIRST)
    assert rec.needs_change is False


def test_recommend_change_when_default_is_stereo_but_5_1_english_exists() -> None:
    streams = [
        _audio(0, language="spa", channels=2, default=True),
        _audio(1, language="eng", channels=6, default=False),
    ]
    rec = recommend_default_audio(streams, ENGLISH_FIRST)
    assert rec.needs_change is True
    assert rec.recommended is streams[1]
    assert rec.current_default is streams[0]


def test_recommend_change_when_default_is_non_english() -> None:
    streams = [
        _audio(0, language="spa", channels=6, default=True),
        _audio(1, language="eng", channels=2, default=False),
    ]
    rec = recommend_default_audio(streams, ENGLISH_FIRST)
    assert rec.needs_change is True
    assert rec.recommended is streams[1]


def test_recommend_no_audio_no_change() -> None:
    rec = recommend_default_audio([])
    assert rec.needs_change is False
    assert rec.recommended is None


def test_default_languages_are_spanish_first() -> None:
    assert DEFAULT_PREFERRED_LANGUAGES[:3] == ("spa-ES", "spa-419", "spa")


def test_default_prefers_european_spanish_over_latin() -> None:
    streams = [
        _audio(0, language="spa-419", channels=2, default=True),
        _audio(1, language="spa-ES", channels=2, default=False),
    ]
    assert pick_default_audio(streams) is streams[1]


def test_regionless_spanish_matches_broad_entry() -> None:
    streams = [
        _audio(0, language="spa", channels=6),
        _audio(1, language="eng", channels=2),
    ]
    assert pick_default_audio(streams) is streams[0]


def test_iso639_1_and_2_are_equivalent() -> None:
    streams = [
        _audio(0, language="es-419", channels=2),
        _audio(1, language="spa-419", channels=6),
    ]
    assert pick_default_audio(streams) is streams[1]


def test_script_tag_is_ignored_for_region() -> None:
    streams = [
        _audio(0, language="spa-Latn-ES", channels=2),
        _audio(1, language="es-ES", channels=2),
    ]
    assert pick_default_audio(streams) is streams[0]


def test_region_conflict_defers_to_broad_entry() -> None:
    # MX is neither ES nor 419, so the broad "spa" entry catches it.
    streams = [
        _audio(0, language="spa-MX", channels=2),
        _audio(1, language="eng", channels=6),
    ]
    assert pick_default_audio(streams) is streams[0]


def test_change_style_by_extension() -> None:
    assert change_style(".mkv") == "in-place"
    assert change_style(".MKV") == "in-place"
    assert change_style(".mp4") == "remux"
    assert change_style(".m4v") == "remux"
    assert change_style(".avi") == "none"
    assert change_style(".ts") == "none"
