"""SQLite state: one row per source image."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
  id             INTEGER PRIMARY KEY,
  root           TEXT NOT NULL,
  path           TEXT NOT NULL,            -- relative to root, POSIX separators
  size           INTEGER NOT NULL,
  mtime          REAL NOT NULL,
  width          INTEGER,                  -- display orientation
  height         INTEGER,
  taken          TEXT,                     -- ISO local time, no zone
  make           TEXT, model TEXT, lens TEXT,
  fnumber        REAL, exposure REAL, iso INTEGER, focal REAL,
  has_gps        INTEGER NOT NULL DEFAULT 0,
  raw_name       TEXT,
  src_title      TEXT, src_caption TEXT, src_keywords TEXT,
  folder         TEXT NOT NULL,
  year           TEXT,
  album          TEXT NOT NULL,
  album_title    TEXT NOT NULL,
  lr_pick        INTEGER, lr_rating INTEGER, lr_keywords TEXT, lr_collections TEXT,
  status         TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'picked', 'rejected')),
  public_id      TEXT UNIQUE,
  title          TEXT, caption TEXT, alt TEXT, tags TEXT,
  focus_x        REAL, focus_y REAL,
  build          TEXT,                     -- JSON result of the last render
  built_at       TEXT,
  pushed_hash    TEXT, pushed_at TEXT,
  missing        INTEGER NOT NULL DEFAULT 0,
  first_seen     TEXT NOT NULL,
  last_seen      TEXT NOT NULL,
  UNIQUE (root, path)
);
CREATE INDEX IF NOT EXISTS photos_album ON photos(album);
CREATE INDEX IF NOT EXISTS photos_status ON photos(status);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);

-- Content analysis (darkroom analyze). One row per analysed photo.
CREATE TABLE IF NOT EXISTS analysis (
  photo_id        INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  version         TEXT NOT NULL,
  src_size        INTEGER NOT NULL,
  src_mtime       REAL NOT NULL,
  category        TEXT NOT NULL,         -- people | animals | people+animals | scene
  people          INTEGER NOT NULL,      -- persons detected
  people_in_focus INTEGER NOT NULL,      -- persons that are sharp
  people_role     TEXT NOT NULL,         -- subject | background | none
  largest_person  REAL NOT NULL,         -- area fraction of the biggest person box
  animals         INTEGER NOT NULL,
  animal_role     TEXT NOT NULL,         -- subject | background | none
  species         TEXT,                  -- JSON [{name, group, score, count, in_focus}]
  scenes          TEXT,                  -- JSON [{name, score}]
  sharpness       REAL NOT NULL,         -- sharpest-region energy of the frame (focus reference)
  detections      TEXT NOT NULL,         -- JSON, normalised boxes
  analyzed_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS analysis_category ON analysis(category);
-- Face visibility for photos whose people are only in the background (darkroom analyze --faces).
CREATE TABLE IF NOT EXISTS faces (
  photo_id       INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  version        TEXT NOT NULL,
  people_checked INTEGER NOT NULL,       -- background people big enough to show a face
  visible        INTEGER NOT NULL,       -- faces found at >= min_face_px in the original
  details        TEXT NOT NULL,          -- JSON
  checked_at     TEXT NOT NULL
);
-- Whole-image CLIP embeddings (float16), for duplicates, aesthetics and text search later.
CREATE TABLE IF NOT EXISTS embeddings (
  photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  model    TEXT NOT NULL,
  dim      INTEGER NOT NULL,
  vec      BLOB NOT NULL
);
-- Review rounds (darkroom review): a named selection reviewed on its own screen; decisions live in photos.status.
CREATE TABLE IF NOT EXISTS rounds (
  name     TEXT PRIMARY KEY,
  preset   TEXT,
  filters  TEXT NOT NULL,                -- JSON of the selection that made the round
  created  TEXT NOT NULL,
  updated  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS round_photos (
  round    TEXT NOT NULL REFERENCES rounds(name) ON DELETE CASCADE,
  photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
  PRIMARY KEY (round, photo_id)
);
-- Every keep / skip made on a review screen, oldest first.
CREATE TABLE IF NOT EXISTS marks (
  round    TEXT NOT NULL,
  photo_id INTEGER NOT NULL,
  status   TEXT NOT NULL,
  at       TEXT NOT NULL
);
-- Caption drafts (darkroom captions): one per photo. Only `approve` copies the text into photos.caption.
CREATE TABLE IF NOT EXISTS caption_drafts (
  photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  text     TEXT NOT NULL,
  status   TEXT NOT NULL DEFAULT 'draft',  -- draft | approved | rejected
  source   TEXT,                           -- backend name, an import file, or "edit"
  lint     TEXT,                           -- JSON list of problems found when saved
  created  TEXT NOT NULL,
  updated  TEXT NOT NULL
);
-- Competing caption suggestions for a photo (darkroom captions compare): one per source, picked on the review screen.
CREATE TABLE IF NOT EXISTS caption_candidates (
  photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
  source   TEXT NOT NULL,
  text     TEXT NOT NULL,
  lint     TEXT,
  seconds  REAL,
  created  TEXT NOT NULL,
  PRIMARY KEY (photo_id, source)
);
-- Tag suggestions (darkroom tags): one per photo. Only `approve` copies them into photos.tags.
CREATE TABLE IF NOT EXISTS tag_drafts (
  photo_id INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  tags     TEXT NOT NULL,                  -- JSON list of vocabulary slugs
  status   TEXT NOT NULL DEFAULT 'draft',  -- draft | approved | rejected
  source   TEXT,                           -- rules | vision+rules | import | edit
  created  TEXT NOT NULL,
  updated  TEXT NOT NULL
);
-- Tiny greyscale layout (32x32, mean-removed, unit norm, float16) for duplicate checks (darkroom groups).
CREATE TABLE IF NOT EXISTS layouts (
  photo_id  INTEGER PRIMARY KEY REFERENCES photos(id) ON DELETE CASCADE,
  src_size  INTEGER NOT NULL,
  src_mtime REAL NOT NULL,
  vec       BLOB NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    return con


def get_meta(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))
