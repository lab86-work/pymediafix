"""Tests for the CLI end to end (in-memory DB via PMF_DB env)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from pymediafix.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "pymediafix" in result.output


def test_library_add_list_remove(tmp_path: Path) -> None:
    media = tmp_path / "media"
    (media / "Movie (2020)").mkdir(parents=True)
    (media / "Movie (2020)" / "Movie (2020).mkv").touch()

    env = {"PMF_DB": str(tmp_path / "test.db")}
    add = runner.invoke(app, ["library", "add", "movies", str(media), "--type", "movie"], env=env)
    assert add.exit_code == 0, add.output

    lst = runner.invoke(app, ["library", "list"], env=env)
    assert lst.exit_code == 0
    assert "movies" in lst.output
    assert "movie" in lst.output

    rm = runner.invoke(app, ["library", "remove", "movies", "--yes"], env=env)
    assert rm.exit_code == 0, rm.output
    assert "movies" not in runner.invoke(app, ["library", "list"], env=env).output


def test_scan_and_files_list(tmp_path: Path) -> None:
    shows = tmp_path / "shows"
    (shows / "Show" / "Season 01").mkdir(parents=True)
    (shows / "Show" / "Season 01" / "Show.S01E01.mkv").touch()

    env = {"PMF_DB": str(tmp_path / "test.db")}
    assert (
        runner.invoke(
            app, ["library", "add", "shows", str(shows), "--type", "show"], env=env
        ).exit_code
        == 0
    )

    scan_result = runner.invoke(app, ["scan", "shows", "--no-progress"], env=env)
    assert scan_result.exit_code == 0, scan_result.output
    assert "1 files" in scan_result.output

    list_result = runner.invoke(app, ["files", "list", "--library", "shows"], env=env)
    assert list_result.exit_code == 0
    assert "Layout" in list_result.output

    json_result = runner.invoke(app, ["files", "list", "--library", "shows", "--json"], env=env)
    assert json_result.exit_code == 0
    payload = json.loads(json_result.output)
    assert payload[0]["rel_path"] == "Show/Season 01/Show.S01E01.mkv"
    assert payload[0]["layout_status"] == "standard"

    stats_result = runner.invoke(app, ["files", "stats"], env=env)
    assert stats_result.exit_code == 0
    assert "shows" in stats_result.output


def test_files_list_json(tmp_path: Path) -> None:
    shows = tmp_path / "shows"
    (shows / "Show").mkdir(parents=True)
    (shows / "Show" / "Show.S01E01.mkv").touch()

    env = {"PMF_DB": str(tmp_path / "test.db")}
    runner.invoke(app, ["library", "add", "shows", str(shows), "--type", "show"], env=env)
    runner.invoke(app, ["scan", "shows", "--no-progress"], env=env)

    result = runner.invoke(app, ["files", "list", "--json", "--limit", "0"], env=env)
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert len(payload) == 1
    assert payload[0]["rel_path"] == "Show/Show.S01E01.mkv"
    assert payload[0]["status"] == "present"
    assert payload[0]["extension"] == ".mkv"


def test_scan_unknown_library_fails(tmp_path: Path) -> None:
    env = {"PMF_DB": str(tmp_path / "test.db")}
    result = runner.invoke(app, ["scan", "nope", "--no-progress"], env=env)
    assert result.exit_code != 0
    assert "unknown library" in result.output


def test_library_add_requires_valid_type(tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    env = {"PMF_DB": str(tmp_path / "test.db")}
    result = runner.invoke(
        app, ["library", "add", "bad", str(media), "--type", "documentary"], env=env
    )
    assert result.exit_code != 0
    assert "invalid media type" in result.output
