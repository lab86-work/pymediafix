"""Path and file-type helpers shared across modules."""

from __future__ import annotations

from pathlib import PurePosixPath

VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mkv",
        ".mp4",
        ".m4v",
        ".avi",
        ".mov",
        ".wmv",
        ".flv",
        ".webm",
        ".mpg",
        ".mpeg",
        ".ts",
        ".m2ts",
        ".divx",
        ".3gp",
        ".ogv",
        ".vob",
        ".iso",
    }
)

# Image extensions accepted for artwork (video, season and show level).
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tbn"}
)

# Directories that are never media content and should be skipped while scanning.
SKIP_DIRNAMES: frozenset[str] = frozenset(
    {
        "@eaDir",
        "#recycle",
        ".thumbnails",
        ".stfolder",
        ".stversions",
        "lost+found",
        "$RECYCLE.BIN",
        "System Volume Information",
    }
)


def is_video_file(name: str) -> bool:
    """Return True if *name* looks like a video file (by extension)."""
    return suffix_of(name) in VIDEO_EXTENSIONS


def is_nfo_file(name: str) -> bool:
    """Return True if *name* is an .nfo metadata file."""
    return suffix_of(name) == ".nfo"


def is_image_file(name: str) -> bool:
    """Return True if *name* is an image/artwork file (by extension)."""
    return suffix_of(name) in IMAGE_EXTENSIONS


def suffix_of(name: str) -> str:
    """Return the lower-cased extension of *name* including the dot."""
    return PurePosixPath(name).suffix.lower()


def is_skipped_dir(name: str) -> bool:
    """Return True if *name* is a hidden or otherwise skipped directory."""
    return name.startswith(".") or name in SKIP_DIRNAMES


def is_skipped_file(name: str) -> bool:
    """Return True if *name* is a hidden file."""
    return name.startswith(".")
