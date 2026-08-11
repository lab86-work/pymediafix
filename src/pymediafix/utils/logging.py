"""Logging helpers. Status/progress goes to stderr so stdout stays clean for data output."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler

CONSOLE = Console(stderr=True)


def setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=CONSOLE, show_path=False, rich_tracebacks=True)],
    )


def error_log_path(suffix: str) -> Path:
    """Return the path of a per-run error log under the data directory."""
    from pymediafix.config import data_dir

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    path = data_dir() / "logs" / f"errors-{stamp}-{suffix}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def write_error_log(path: Path, errors: list[tuple[str, str]]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for file, message in errors:
            fh.write(f"{file}\t{message}\n")
