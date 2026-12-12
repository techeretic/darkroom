"""Read picks, ratings, keywords and collections from Lightroom Classic catalogs.

Catalogs are copied to a temp dir and opened read-only, so an open Lightroom
session on another machine is never disturbed.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
from pathlib import Path, PurePosixPath

from . import db

_QUERY = """
SELECT lower(f.baseName) AS base,
       substr(i.captureTime, 1, 19) AS taken,
       i.pick, i.rating,
       (SELECT group_concat(k.name, '|') FROM AgLibraryKeywordImage ki
          JOIN AgLibraryKeyword k ON k.id_local = ki.tag
         WHERE ki.image = i.id_local AND k.name IS NOT NULL) AS keywords,
       (SELECT group_concat(c.name, '|') FROM AgLibraryCollectionImage ci
          JOIN AgLibraryCollection c ON c.id_local = ci.collection
         WHERE ci.image = i.id_local) AS collections
FROM Adobe_images i
JOIN AgLibraryFile f ON f.id_local = i.rootFile
"""

# Suffixes Lightroom and Photoshop add to exported file names.
_EXPORT_SUFFIX = re.compile(r"(?:-Enhanced(?:-NR|-SR)?|-Edit|-HDR|-Pano|-\d+)$", re.IGNORECASE)


def base_name(raw_name: str | None, path: str) -> str:
    if raw_name:
        return PurePosixPath(raw_name).stem.lower()
    stem = PurePosixPath(path).stem
    while True:
        cleaned = _EXPORT_SUFFIX.sub("", stem)
        if cleaned == stem:
            return stem.lower()
        stem = cleaned


def _merge(a: tuple | None, b: tuple) -> tuple:
    if a is None:
        return b
    picks = (a[0], b[0])
    pick = 1 if 1 in picks else (-1 if -1 in picks else 0)  # a pick on any copy wins
    rating = max(x for x in (a[1], b[1], 0) if x is not None)
    kw = "|".join(sorted({*filter(None, (a[2] or "").split("|")), *filter(None, (b[2] or "").split("|"))}))
    col = "|".join(sorted({*filter(None, (a[3] or "").split("|")), *filter(None, (b[3] or "").split("|"))}))
    return (pick, rating, kw or None, col or None)


def read_catalog(path: Path) -> dict[tuple[str, str], tuple]:
    out: dict[tuple[str, str], tuple] = {}
    with tempfile.TemporaryDirectory(prefix="darkroom-lr-") as tmp:
        copy = Path(tmp) / "catalog.lrcat"
        shutil.copyfile(path, copy)
        wal = path.with_name(path.name + "-wal")
        if wal.exists():
            shutil.copyfile(wal, copy.with_name(copy.name + "-wal"))
        con = sqlite3.connect(copy)
        try:
            for base, taken, pick, rating, kw, col in con.execute(_QUERY):
                if not base or not taken:
                    continue
                key = (base, taken)
                value = (int(pick or 0), int(rating or 0), kw, col)
                out[key] = _merge(out.get(key), value)
        finally:
            con.close()
    return out


def import_catalogs(con: sqlite3.Connection, catalogs: list[Path], force: bool = False) -> dict:
    stats = {"catalogs": 0, "skipped": 0, "matched": 0, "picks": 0, "rated": 0, "errors": []}
    merged: dict[tuple[str, str], tuple] = {}
    changed = force
    for cat in catalogs:
        mtime = str(cat.stat().st_mtime)
        if db.get_meta(con, f"lrcat:{cat}") != mtime:
            changed = True
        stats["catalogs"] += 1
    if not changed:
        stats["skipped"] = len(catalogs)
        return stats
    for cat in catalogs:
        try:
            entries = read_catalog(cat)
        except sqlite3.DatabaseError as e:  # a damaged catalog must not block the others
            stats["errors"].append((cat, str(e)))
            continue
        for key, value in entries.items():
            merged[key] = _merge(merged.get(key), value)
    for row in con.execute("SELECT id, path, raw_name, taken FROM photos").fetchall():
        if not row["taken"]:
            continue
        hit = merged.get((base_name(row["raw_name"], row["path"]), row["taken"]))
        if hit is None:
            continue
        pick, rating, kw, col = hit
        con.execute(
            "UPDATE photos SET lr_pick = ?, lr_rating = ?, lr_keywords = ?, lr_collections = ? WHERE id = ?",
            (pick, rating, kw, col, row["id"]),
        )
        stats["matched"] += 1
        stats["picks"] += pick == 1
        stats["rated"] += rating > 0
    for cat in catalogs:
        db.set_meta(con, f"lrcat:{cat}", str(cat.stat().st_mtime))
    con.commit()
    return stats
