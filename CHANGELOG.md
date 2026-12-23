# Changelog

All notable changes to darkroom. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and darkroom uses [semantic versioning](https://semver.org/). While it is 0.x, a minor version may change
commands or config. The reasoning behind each change is in the [decision log](docs/DECISIONS.md).

## [Unreleased]

### Added

- **`darkroom tags`** ([D-031](docs/DECISIONS.md#d-031)): tag photos from a short, fixed list (macro,
  animals, water...) so a site can be browsed by kind of photo. `suggest` uses rules from the lens,
  analysis and scene labels, plus an optional vision model that may only choose from the list. `review`
  shows tag chips on the review screen. `approve`, `set`, `list`, `reject` and `vocab` work from the
  terminal. Only approved tags reach `photos.tags` and the manifest.
- **Photos from other tools are kept** ([D-032](docs/DECISIONS.md#d-032)): `push` and the review screen no longer
  drop published photos this database doesn't know, and `--prune` leaves their files alone. Opt out with
  `--remove-unknown` or `[r2] keep_unknown = false`. **Changed default:** `--prune` used to delete such files.

## [0.2.0] - 2026-12-14

darkroom now covers the whole path from an archive to a captioned, published library: cull what you have,
review it a round at a time, caption the keepers in your own voice, and publish incrementally. This is the
first tagged release.

### Highlights

- **`darkroom review`**: one command from archive to decisions. It runs any missing analysis, selects a
  round with a preset or filters, renders it with the publish pipeline and opens a private review screen.
- **`darkroom captions`**: drafts captions from the photo and its EXIF with any OpenAI-compatible model,
  lints them, and lets several models compete blind on the review screen. Nothing goes live until you
  approve it.
- **Culling without a GPU**: bursts, near-duplicates, re-exports and copies are grouped, with a suggested
  keeper, and every photo gets an aesthetic score.
- **Faster, tidier publishing**: concurrent uploads, the manifest sent last, `--prune` for leftovers and
  `--refresh-headers` to fix download names in place.

### Added

**Cull** ([D-017](docs/DECISIONS.md#d-017), [D-018](docs/DECISIONS.md#d-018))
- Groups bursts (time gap and CLIP similarity), near-duplicates in an album, re-exports and copies across
  folders, and suggests the best frame of each by sharpness, then score.
- An aesthetic score for every photo from a small linear head on the stored CLIP embeddings, with no GPU
  and in well under a second for thousands of photos.
- `darkroom groups` (with `--sheets DIR` for contact sheets); `--best-of-group` and `--min-score` on
  `ls`, `pick` and `preview`; `ls --sort score` and `ls --sheet FILE`; `report --best N`.

**Review and preview** ([D-020](docs/DECISIONS.md#d-020), [D-025](docs/DECISIONS.md#d-025), [D-027](docs/DECISIONS.md#d-027))
- `darkroom preview`: a private gallery rendered with the exact publish pipeline, with keep / skip /
  undecided from the full-screen viewer and wallpaper and original downloads.
- `darkroom preview --repeats`: picked photos that match in both content and composition, shown side by
  side with a suggested keeper.
- `darkroom review`:
  - **Rounds:** presets `best`, `animals`, `landscapes` and `no-people`, or any filters, plus your own
    presets in `[review.presets]`. Each round is named and has its own folder, so a new round never
    replaces one in progress; `--round` reopens it and `--list` shows the counts.
  - **On the screen:** every photo says why it was selected, and a **check** badge marks anything worth a
    second look.
  - **Publishing from the screen** is off unless you pass `--allow-publish`. It is a dry run first, then a
    confirmed, single-use publish.
  - **Limits:** a round is capped at `--max-photos` (300), best scores first.
- Already published photos reuse their publish renders (hard links) instead of rendering again.

**Captions** ([D-026](docs/DECISIONS.md#d-026), [D-029](docs/DECISIONS.md#d-029), [D-030](docs/DECISIONS.md#d-030))
- `photos.caption` goes out in the manifest; a caption set in darkroom wins over one from Lightroom.
- `darkroom captions draft | export | import | list | lint | approve | reject | review`:
  - **What the backend sees:** a small JPEG with all metadata stripped, plus facts from the photo
    (camera, lens, exposure, date, album, analysis). Impossible EXIF values are dropped.
  - **Rules:** built-in, plus your own style guide via `[captions] style`.
  - **Lint:** em dashes, stock phrases, references to other photos, length and model preambles. A failing
    draft can't be approved without `--force`.
  - **Safety:** drafts are stored separately and never replace a published caption until approved.
- Blind comparison:
  - `captions draft --compare` and `captions compare RUN.jsonl` store candidates from several sources.
  - The review screen shows them as A/B/C in a stable shuffle, with **Reveal sources** and a tally.
  - Approving credits the candidate whose text was approved, or records `edit:<source>`.
- `captions draft --out FILE --url --model --extra`, plus `[captions] max_tokens` and `extra`, for
  comparing models and reasoning models. Inline `<think>` blocks are stripped.

**Publish** ([D-021](docs/DECISIONS.md#d-021), [D-022](docs/DECISIONS.md#d-022), [D-023](docs/DECISIONS.md#d-023))
- Concurrent uploads (`[r2] upload_jobs`, default 8, or `--jobs`). The manifest is sent last and only if
  every image succeeded.
- `push --prune` deletes objects no pick uses any more, after the new manifest is up.
- `push --refresh-headers` rewrites download file names in place after an album or title change, with no
  re-upload.
- The licence and credit are per-site settings written into every wallpaper and original.

**Albums**
- `[albums.overrides]` entries can name single files as well as folders, so a stray photo can move to
  the right album without touching the archive.

### Changed

- The manifest drops blank captions and titles instead of sending whitespace.

### Fixed

- Captions made only of spaces no longer reach the manifest.

### Docs

- A README rewrite with diagrams, screenshots of the review screen, viewer, publish dialog and caption
  comparison, and a project page at <https://darkroom.prathamesh.dev>.
- A decision log of 30 entries explaining each choice and its alternatives.

### Upgrading from 0.1.0

- New tables (`rounds`, `round_photos`, `marks`, `caption_drafts`, `caption_candidates`, `layouts`) are created
  automatically on first run. Your existing index, picks and public ids are kept.
- All new config keys are optional and have defaults. Unknown keys are still an error, so compare against
  [`darkroom.example.toml`](darkroom.example.toml) if you copied an old config.
- Download file names now follow album titles. If you renamed albums, run
  `darkroom push --yes --refresh-headers` once.

## [0.1.0] - 2026-12-12

The first public version.

- `scan`: indexes `<year>/<event>/` export folders read-only, with Lightroom Classic picks, ratings,
  keywords and collections read from a temporary catalog copy.
- `analyze`, `report` and `inspect`: people (in focus or background, subject or not), animals by species,
  scene types and visible faces, on a local GPU.
- `ls`, `pick`, `reject`, `unpick` and `set`, with a people guard and a full-resolution face check behind
  `--people hidden` ([D-015](docs/DECISIONS.md#d-015)), and `stage` for planning copies.
- `build`: AVIF and WebP web sizes, desktop, ultrawide and phone wallpapers, share cards and a scrubbed
  full-size original. Each build checks its own output for leaked GPS, serial or owner data.
- `manifest`, `push` and `verify`: content-addressed uploads to Cloudflare R2 and `photos.json` /
  `albums.json` for any static site.

[0.2.0]: https://github.com/techeretic/darkroom/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/techeretic/darkroom/releases/tag/v0.1.0
