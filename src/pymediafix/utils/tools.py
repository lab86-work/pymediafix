"""External tool discovery.

pymediafix shells out to ffmpeg-family tools for probing and (future)
container edits. They are optional at runtime: commands that need a tool warn
and print an install hint instead of failing at import time.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass

# Ubuntu package that provides the tool. Used only in the install hint.
_INSTALL_HINTS: dict[str, str] = {
    "ffprobe": "sudo apt install ffmpeg",
    "ffmpeg": "sudo apt install ffmpeg",
    "mkvpropedit": "sudo apt install mkvtoolnix",
}


@dataclass(frozen=True)
class Tool:
    name: str
    path: str

    @property
    def install_hint(self) -> str:
        return _INSTALL_HINTS.get(self.name, "")


def find_tool(name: str) -> Tool | None:
    """Return the resolved path for *name*, or None if not installed."""
    path = shutil.which(name)
    if path is None:
        return None
    return Tool(name=name, path=path)


def require_tool(name: str) -> Tool:
    """Return the tool or raise a RuntimeError with an install hint."""
    tool = find_tool(name)
    if tool is None:
        hint = _INSTALL_HINTS.get(name, f"please install {name}")
        raise RuntimeError(f"{name!r} is not installed. Install it, e.g. on Ubuntu: `{hint}`")
    return tool
