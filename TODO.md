# Development plan

Tracking the roadmap for pymediafix. Items marked `[x]` are done; everything
else is ordered so each phase delivers a usable, testable increment.

## Phase 0 — Bootstrap `[x]`

- [x] uv project, package layout, dev tooling (ruff, mypy, pytest)
- [x] pre-commit hooks, gitleaks + secret detection, GitHub Actions CI
- [x] README, TODO

## Phase 1 — Scan & database `[x]`

- [x] `library add/list/remove` (one folder = `movie` or `show`)
- [x] Incremental scan: walk -> compare (rel_path, size, mtime) -> sync
- [x] Parallel directory walking (`--jobs`), progress bar + ETA, `Ctrl+C`
      graceful cancel, per-file error tolerance with error log
- [x] WAL mode, batched upserts, `missing` status for vanished files
- [x] `files list/stats` (table + JSON output)
- [ ] Optional file hashing (per-action, e.g. `--hash`) for duplicate detection
- [ ] Schema migrations (Alembic) once models stabilise
- [ ] Job state persisted to DB (resume interrupted long runs)

## Phase 2 — Identification

Identify what each file is, so renames can be planned and applied safely.

- [ ] Filename parsing with `guessit` (same engine as Medusa/SickChill):
      `Show.Name.S01E02.1080p.WEB-DL.mkv`, multi-episodes, specials, movies,
      year disambiguation
- [ ] Folder-to-title matching: parse show/movie folder names, fuzzy match
- [ ] Metadata providers: TMDB primary, TVDB/TVMaze fallback; cache responses
      in DB so re-runs don't hit the network (respect rate limits)
- [ ] `show`/`movie` models in DB: title, year, ids, seasons/episodes, artwork,
      watched state (future)
- [ ] Dry-run rename plan: report old -> new with preview and explicit
      confirmation before touching anything

## Phase 3 — Actions

Each action = a cancellable, resumable job with per-item error logging.

- [ ] Rename files + folders to Jellyfin conventions
      (`Show (year)/Season 01/S01E01 - Title.mkv`,
      `Movie (year)/Movie (year) [quality].ext`)
- [ ] Sidecar file handling: subtitles, `.nfo`, artwork move/rename together
- [ ] NFO creation/update: Kodi/Jellyfin XML (`tvshow.nfo`, per-episode,
      `movie.nfo`) with local fields; idempotent re-checks
- [ ] Artwork download: posters/fanart/backdrops from TMDB; `poster.jpg`,
      `fanart.jpg`, season posters, thumbs
- [ ] MKV header fix (ffmpeg/mkvpropedit) — e.g. add/edit title tags
- [ ] Set default audio track / audio track selection (mkvmerge)
- [ ] Duplicate detection & report (hash + size)
- [ ] Future: transcoding/encoding pipeline (explicitly out of scope for now)

## Phase 4 — Reliability & scale

- [ ] Multiple parallel jobs (queued/persisted), e.g. scan + metadata fetch
- [ ] Rate limiting + caching for metadata providers
- [ ] Benchmark scan on 2 TB library; optimise walk/hash hot paths
- [ ] `pmf plan` / `pmf apply` separation for renames, with rollback log

## Open design questions

- How to map "show or movie" when a library root mixes both (error vs. split).
- Where to store per-job progress so a killed process can resume.
- Whether identification should be fully automatic or confirm-first for
  ambiguous titles.

## Research notes (from Medusa, Kometa, CineSync, Shownamer, Media Organizer)

- **Medusa (pymedusa)**: Python 3, `guessit` for scene/release filename
  parsing, TVDB/TVMaze/TMDB indexers, automatic renaming, poster download,
  `.nfo` generation. The reference for our identification pipeline.
- **Kometa / Plex Meta Manager**: metadata aggregation driven by YAML config;
  idea worth borrowing — user-configurable metadata overrides in a config file.
- **CineSync**: local-library-focused, no heavy indexers; a good model for
  pure-local operation (rename first, metadata later).
- **Shownamer**: small CLI, TVmaze + OMDb, regex-based renaming — validates the
  "parse filename -> fetch metadata -> rename" flow.
- **Media Organizer**: scripts + curses UI; shows that a TUI can work, but we
  stay CLI-first for scriptability.
