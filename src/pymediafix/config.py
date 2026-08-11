"""Runtime configuration: paths for the config file and the SQLite database.

Paths follow the XDG base directory spec but can be overridden with the
``PMF_CONFIG_DIR``, ``PMF_DATA_DIR`` and ``PMF_DB`` environment variables.
"""

from __future__ import annotations

import os
from pathlib import Path


def config_dir() -> Path:
    """Return the directory holding pymediafix configuration files."""
    override = os.environ.get("PMF_CONFIG_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "pymediafix"


def data_dir() -> Path:
    """Return the directory holding pymediafix state (e.g. the database)."""
    override = os.environ.get("PMF_DATA_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "pymediafix"


def config_file() -> Path:
    """Return the path to the configuration file."""
    return config_dir() / "config.toml"


def db_path() -> Path:
    """Return the path to the SQLite database file."""
    override = os.environ.get("PMF_DB")
    if override:
        return Path(override)
    return data_dir() / "pymediafix.db"


def ensure_dirs() -> None:
    """Create the config and data directories if they do not exist."""
    config_dir().mkdir(parents=True, exist_ok=True)
    data_dir().mkdir(parents=True, exist_ok=True)
