"""Index source folders into SQLite. Never writes to the sources."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from . import db
from .config import Config
from .util import humanize_folder, slugify

EXIF_TAGS = [
    "Make", "Model", "LensModel", "FNumber", "ExposureTime", "ISO", "FocalLength",
    "DateTimeOriginal", "GPSLatitude", "GPSLongitude", "RawFileName",
    "ImageWidth", "ImageHeight", "Orientation", "Title", "Description", "Subject",
]
BATCH = 250


class ScanError(Exception):
    pass


def _excluded(name: str, patterns: list[str]) -> bool:
    return any(fnmatch(name, p) for p in patterns)


def walk(root: Path, include: list[str], exclude: list[str]) -> Iterator[Path]:
    include = [p.lower() for p in include]
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _excluded(d, exclude))
        for name in sorted(filenames):
            if _excluded(name, exclude):
                continue
            if any(fnmatch(name.lower(), p) for p in include):
                yield Path(dirpath) / name


def exiftool_json(paths: list[Path]) -> list[dict]:
    if not paths:
        return []
    with tempfile.NamedTemporaryFile("w", suffix=".args", delete=False, encoding="utf-8") as fh:
        fh.write("\n".join(str(p) for p in paths))
        argfile = fh.name
    try:
        proc = subprocess.run(
            ["exiftool", "-json", "-n", "-fast", "-charset", "filename=utf8",
             *[f"-{t}" for t in EXIF_TAGS], "-@", argfile],
            capture_output=True,
        )
    finally:
        os.unlink(argfile)
    if not proc.stdout.strip():
        if proc.returncode:
            raise ScanError(proc.stderr.decode(errors="replace").strip())
        return []
    return json.loads(proc.stdout)


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _taken(value) -> str | None:
    if not isinstance(value, str) or len(value) < 19 or value.startswith("0000"):
        return None
    return value[:10].replace(":", "-") + "T" + value[11:19]


def _join(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, list):
        return "|".join(str(v) for v in value)
    return str(value)


def parse_exif(d: dict) -> dict:
    w, h = d.get("ImageWidth"), d.get("ImageHeight")
    if d.get("Orientation") in (5, 6, 7, 8):
        w, h = h, w
    iso = _num(d.get("ISO"))
    return {
        "width": w,
        "height": h,
        "taken": _taken(d.get("DateTimeOriginal")),
        "make": d.get("Make"),
        "model": d.get("Model"),
        "lens": d.get("LensModel"),
        "fnumber": _num(d.get("FNumber")),
        "exposure": _num(d.get("ExposureTime")),
        "iso": int(iso) if iso else None,
        "focal": _num(d.get("FocalLength")),
        "has_gps": int(d.get("GPSLatitude") is not None or d.get("GPSLongitude") is not None),
        "raw_name": d.get("RawFileName"),
        "src_title": _join(d.get("Title")),
        "src_caption": _join(d.get("Description")),
        "src_keywords": _join(d.get("Subject")),
    }


def album_for(rel: str, taken: str | None, overrides: dict[str, str]) -> tuple[str, str | None, str, str]:
    """Return (folder, year, album slug, album title) for a root-relative file path."""
    parts = PurePosixPath(rel).parts[:-1]
    folder = "/".join(parts)
    year = next((p for p in parts if re.fullmatch(r"(19|20)\d\d", p)), None) or (taken[:4] if taken else None)
    title = None
    for pattern, override in overrides.items():  # a pattern may name a folder or a single file
        if fnmatch(folder, pattern) or fnmatch(rel, pattern):
            title = override
            break
    if title is None:
        events = [p for p in parts if not re.fullmatch(r"(19|20)\d\d", p)]
        title = humanize_folder(events[-1]) if events else (year or "Unsorted")
        if year and title != year:  # "2024 Diwali" / "Diwali 2026" inside a 2024/2026 album
            title = re.sub(rf"^{year}\s+|\s+{year}$", "", title) or title
    slug = slugify(title)
    if year and not slug.startswith(year):
        slug = f"{year}-{slug}"
    return folder, year, slug, title


_UPSERT = """
INSERT INTO photos (root, path, size, mtime, width, height, taken, make, model, lens, fnumber,
                    exposure, iso, focal, has_gps, raw_name, src_title, src_caption, src_keywords,
                    folder, year, album, album_title, first_seen, last_seen)
VALUES (:root, :path, :size, :mtime, :width, :height, :taken, :make, :model, :lens, :fnumber,
        :exposure, :iso, :focal, :has_gps, :raw_name, :src_title, :src_caption, :src_keywords,
        :folder, :year, :album, :album_title, :now, :now)
ON CONFLICT(root, path) DO UPDATE SET
  size = excluded.size, mtime = excluded.mtime, width = excluded.width, height = excluded.height,
  taken = excluded.taken, make = excluded.make, model = excluded.model, lens = excluded.lens,
  fnumber = excluded.fnumber, exposure = excluded.exposure, iso = excluded.iso,
  focal = excluded.focal, has_gps = excluded.has_gps, raw_name = excluded.raw_name,
  src_title = excluded.src_title, src_caption = excluded.src_caption,
  src_keywords = excluded.src_keywords, missing = 0, last_seen = excluded.last_seen
"""


def scan(con: sqlite3.Connection, cfg: Config, progress: Callable[[int, int], None] | None = None) -> dict:
    src = cfg["sources"]
    stats = {"files": 0, "new": 0, "changed": 0, "unchanged": 0, "missing": 0, "gps": 0}
    stamp = db.now()
    todo: list[tuple[Path, str, Path, os.stat_result]] = []
    seen: set[tuple[str, str]] = set()
    roots = cfg.roots
    if not roots:
        raise ScanError("no [sources] roots configured")
    for root in roots:
        if not root.is_dir():
            raise ScanError(f"source root not found or not mounted: {root}")
        known = {
            r["path"]: (r["size"], r["mtime"])
            for r in con.execute("SELECT path, size, mtime FROM photos WHERE root = ?", (str(root),))
        }
        for path in walk(root, src["include"], src["exclude"]):
            rel = path.relative_to(root).as_posix()
            st = path.stat()
            seen.add((str(root), rel))
            stats["files"] += 1
            old = known.get(rel)
            if old and old[0] == st.st_size and abs(old[1] - st.st_mtime) < 1e-3:
                stats["unchanged"] += 1
                continue
            stats["new" if old is None else "changed"] += 1
            todo.append((root, rel, path, st))

    done = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i : i + BATCH]
        meta = {os.path.normpath(d["SourceFile"]): d for d in exiftool_json([b[2] for b in batch])}
        for root, rel, path, st in batch:
            info = parse_exif(meta.get(os.path.normpath(str(path)), {}))
            folder, year, album, title = album_for(rel, info["taken"], cfg["albums"]["overrides"])
            con.execute(_UPSERT, {
                **info, "root": str(root), "path": rel, "size": st.st_size, "mtime": st.st_mtime,
                "folder": folder, "year": year, "album": album, "album_title": title, "now": stamp,
            })
        con.commit()
        done += len(batch)
        if progress:
            progress(done, len(todo))

    # Files that disappeared keep their decisions but are hidden from builds.
    for row in con.execute(
        f"SELECT id, root, path, missing FROM photos WHERE root IN ({','.join('?' * len(roots))})",
        [str(r) for r in roots],
    ).fetchall():
        gone = (row["root"], row["path"]) not in seen
        if gone:
            stats["missing"] += 1
        if gone != bool(row["missing"]):
            con.execute("UPDATE photos SET missing = ? WHERE id = ?", (int(gone), row["id"]))

    assign_albums(con, cfg)
    stats["gps"] = con.execute("SELECT count(*) FROM photos WHERE has_gps = 1 AND missing = 0").fetchone()[0]
    con.commit()
    return stats


def assign_albums(con: sqlite3.Connection, cfg: Config) -> int:
    """Recompute albums for every row (cheap) so override edits apply without a rescan."""
    changed = 0
    for row in con.execute("SELECT id, path, taken, album, album_title FROM photos").fetchall():
        folder, year, album, title = album_for(row["path"], row["taken"], cfg["albums"]["overrides"])
        if (album, title) != (row["album"], row["album_title"]):
            con.execute(
                "UPDATE photos SET folder = ?, year = ?, album = ?, album_title = ? WHERE id = ?",
                (folder, year, album, title, row["id"]),
            )
            changed += 1
    return changed
