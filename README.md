# pymediafix

Media library manager for Jellyfin. Scans, organizes and renames large TV show
and movie collections (tested against multi-terabyte libraries with tens of
thousands of files).

Everything is a command-line action with live progress, ETA and cancellation.
The SQLite database is the source of truth: it remembers what was scanned,
detects renames/removals between runs, and will back the future
identify/rename/nfo work.

## Status

Phase 1 — **scan & database** — is implemented:

- Register media libraries (`movie` or `show`; a library folder must be one or
  the other).
- Fast, incremental filesystem scan with parallel directory walking, stored in
  SQLite (WAL mode, batched upserts).
- Rename/removal detection: files that vanish are marked `missing` and kept, so
  a future step can match old -> new paths.
- Progress bar with ETA, graceful `Ctrl+C` cancellation (first press cancels,
  second press aborts), per-file error tolerance that keeps going.

Planned work (identification, renaming, nfo, artwork, mkv tooling) is tracked
in [TODO.md](TODO.md).

## Requirements

- Python >= 3.12
- [uv](https://docs.astral.sh/uv/) (dependency and project management)
- [ffmpeg](https://ffmpeg.org/) (`ffprobe`) — required only by `pmf probe`
  (`sudo apt install ffmpeg` on Ubuntu). Missing tools are detected at runtime
  with an install hint.
- [mkvtoolnix](https://mkvtoolnix.download/) (`mkvpropedit`) — required by the
  future `set-default` command for in-place MKV edits.

## Install

```bash
git clone git@github.com:lab86-work/pymediafix.git
cd pymediafix
uv sync --extra dev
```

The `pymediafix` and `pmf` entry points are installed into the project virtual
environment.

## Run from source

No install needed — the CLI runs straight from the checked-out source folder via
the project virtual environment:

```bash
uv run pmf --help            # run without activating the venv
uv run pmf scan shows        # any pmf command works
```

Alternatively activate the venv once and use `pmf` directly:

```bash
source .venv/bin/activate
pmf --help
```

All examples below work identically whether run from the source folder or from
an installed copy.

## Run on a remote server

Build the wheel and run `pmf` on another machine over SSH with `remote.sh`
(reads `DEPLOY_*` variables from `.env`, see `.env.sample`):

```bash
cp .env.sample .env        # fill in DEPLOY_HOST, DEPLOY_USER, ...
./remote.sh --build -- scan shows
```

Everything after `--` is passed to `pmf` on the server. After deploying, the
wheel is installed in the server venv, so you can SSH in and run it directly:

```bash
ssh nas.lan
/home/lsk/pymediafix/venv/bin/pmf help
```

Re-deploy only when the code changes; other `pmf` commands run straight on the
server.

## Quickstart

```bash
# Register a folder of movies and a folder of shows
pmf library add movies /mnt/media/movies --type movie
pmf library add shows  /mnt/media/shows  --type show

# Scan both (fast: skips unchanged files; parallel walkers)
pmf scan shows --jobs 8
pmf refresh shows      # force full re-read ignoring cached size/mtime

# Inspect the database
pmf library list
pmf files list --library shows --missing
pmf files stats
pmf files list --library shows --json > shows.json

# Probe containers (audio/video streams) — skips already-probed files
pmf probe shows --jobs 8
pmf probe shows --force     # re-probe everything

# Check layout, nfo/artwork and default-audio track health
pmf verify shows

# Ctrl+C during a scan cancels gracefully and keeps partial results
```

## Commands

| Command                    | Description                                             |
| -------------------------- | ------------------------------------------------------- |
| `library add NAME PATH --type movie\|show` | Register a library.                          |
| `library list`             | List libraries with present/missing file counts.        |
| `library remove NAME`      | Remove a library and its file records.                  |
| `scan LIBRARY [--jobs N] [--force] [--no-progress]` | Incremental scan.                    |
| `refresh [LIBRARY]`        | Force re-read of one or all libraries.                  |
| `probe [LIBRARY] [--jobs N] [--force] [--no-progress]` | Probe containers with ffprobe.     |
| `files list [--library N] [--type T] [--status S] [--missing] [--non-standard] [--limit N] [--json]` | Query scanned files. |
| `files stats [--library N]`| Per-library counts and total sizes.                     |
| `verify [--library N] [--language LIST]` | Report layout, nfo, artwork and default-audio problems. |
| `info`                     | Show database/config paths and version.                 |
| `--version`, `--verbose`   | Global options.                                         |

Run `pmf --help` and `pmf COMMAND --help` for details.

## Configuration

Paths follow the XDG spec and can be overridden with environment variables:

| Variable         | Default                                   |
| ---------------- | ----------------------------------------- |
| `PMF_DB`         | `~/.local/share/pymediafix/pymediafix.db` |
| `PMF_DATA_DIR`   | `~/.local/share/pymediafix`               |
| `PMF_CONFIG_DIR` | `~/.config/pymediafix`                    |

Error logs for failed items are written to `PMF_DATA_DIR/logs/`.

## Architecture

```
pmf scan <library>
    ├─ walk phase    parallel os.scandir trees (workers), skips hidden/system dirs
    ├─ compare phase (rel_path, size, mtime) vs DB -> new/updated/unchanged
    └─ sync phase    batched INSERT ... ON CONFLICT DO UPDATE, mark vanished as 'missing'
```

- `Library` = one root folder, one media type (`movie` | `show`). Files may live
  in subfolders by show/season, nested arbitrarily, or flat at the root; the
  relative path is preserved for later identification.
- `MediaFile` = path, rel_path, parent_dir, size, mtime, status, plus the
  Jellyfin-style sidecar columns (`nfo_path`, `image_path`) and a
  `layout_status` flag (`standard` when a show episode sits at
  `RootFolder/ShowName/SeasonXX/<file>`, or a movie sits flat at the root).
- `FolderMetadata` = per show/season folder rows tracking `tvshow.nfo`/
  `season.nfo`, `poster` and `fanart` artwork.
- `MediaStream` = one row per container stream probed by `ffprobe`: index,
  type, codec, language, audio channels/layout/sample rate, video
  width/height, and the `default`/`forced` dispositions. `pmf probe` reads only
  the container header/index (capped with `-analyzeduration`/`-probesize`), so
  it never reads whole files; unchanged files are skipped via
  `last_probed_at` + `size`/`mtime`.
- Default-audio rule (language-first): `pmf verify` flags a file when its
  current default audio track isn't the preferred language track with the most
  channels. The default preference list is
  `spa-ES, spa-419, spa, eng` — European Spanish first, then Latin American,
  then any Spanish, then English. Override with
  `pmf verify --language "spa-419,spa-ES,spa,eng"`. If **no** audio track
  matches a preferred language (e.g. only `zxx`/`und` tracks), nothing is
  recommended and the file is left as-is.
  Language matching normalises tags across formats (`spa`/`es`, `spa-ES`,
  `es-419`, `spa-Latn-ES`...): a region entry matches that exact region, a
  regionless `spa` matches any Spanish variant, and a regionless track is
  assumed to be the earliest listed region. The change method is reported per
  container: MKV = in-place (`mkvpropedit`), MP4/M4V/MOV = remux (needs an
  explicit flag), others = not changeable.
- Scanner design notes:
  - Incremental: unchanged files (same `rel_path` + `size` + `mtime` +
    sidecars) are skipped entirely.
  - Metadata: `.nfo`/image files sharing a video's basename are attached to it;
    folder-level `tvshow.nfo`, `poster.*`, `fanart.*` (shows) and `season.nfo`,
    `poster.*` (season folders) populate `FolderMetadata`.
  - Keep going: unreadable files/dirs are logged (and written to an error log),
    never fatal.
  - Parallel: top-level directories are split across `--jobs` threads; the
    GIL is released during `os.scandir`/`stat`, so this scales on network/NAS
    storage.
  - Database: SQLite with WAL, `synchronous=NORMAL`, batched upserts.

## Development

A `Makefile` wraps the common commands (regenerate the table below with
`make readme`):

<!-- make:start -->

| Command | Description |
| --- | --- |
| `make help` | Show available targets |
| `make test` | Run the test suite |
| `make lint` | Lint with ruff |
| `make format` | Format code with ruff |
| `make typecheck` | Type-check with mypy |
| `make build` | Build the package into dist/ |
| `make install` | Install project and dev dependencies into the venv |
| `make readme` | Regenerate the Makefile command table in README.md |
| `make clean` | Remove build artifacts and caches |

<!-- make:end -->

`pre-commit` is configured (ruff, mypy, gitleaks, secret detection). Install
once:

```bash
uv run pre-commit install
```

## Related research

Identification and metadata design is informed by the approaches in Medusa
(pymedusa), Kometa/Plex Meta Manager, CineSync, Shownamer and Media Organizer —
see [TODO.md](TODO.md) for details.
