"""Regenerate the Makefile command table in README.md.

Targets documented in the Makefile (those with a `## description`) are
rendered into a markdown table between `<!-- make:start -->` and
`<!-- make:end -->` markers in the Development section.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = ROOT / "Makefile"
README = ROOT / "README.md"

START = "<!-- make:start -->"
END = "<!-- make:end -->"

TARGET_RE = re.compile(r"^([a-zA-Z_-]+):.*##\s*(.+)$")


def make_table() -> str:
    rows = []
    for line in MAKEFILE.read_text().splitlines():
        m = TARGET_RE.match(line)
        if m:
            rows.append(f"| `make {m.group(1)}` | {m.group(2)} |")
    header = "| Command | Description |\n| --- | --- |"
    return f"{START}\n\n{header}\n{chr(10).join(rows)}\n\n{END}"


def main() -> None:
    readme = README.read_text()
    if START not in readme or END not in readme:
        raise SystemExit(
            f"README.md is missing the {START!r} / {END!r} markers"
        )
    readme = re.sub(rf"{START}.*?{END}", make_table(), readme, flags=re.S)
    README.write_text(readme)
    print("README.md updated")
