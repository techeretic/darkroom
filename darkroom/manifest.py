"""photos.json / albums.json: the only contract between darkroom and the site."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .util import shutter, slugify

SCHEMA_VERSION = 1


def camera_name(make: str | None, model: str | None, names: dict[str, str]) -> str | None:
    if not model:
        return make
    if model in names:
        return names[model]
    if make and not model.lower().startswith(make.split()[0].lower()):
        return f"{make.title() if make.isupper() else make} {model}"
    return model


def photo_entry(row: sqlite3.Row, cfg) -> dict:
    b = json.loads(row["build"])
    title = (row["title"] or row["src_title"] or "").strip() or row["album_title"]
    tags = json.loads(row["tags"]) if row["tags"] else [
        t for t in (row["lr_keywords"] or row["src_keywords"] or "").split("|") if t
    ]
    exif = {
        "camera": camera_name(row["make"], row["model"], cfg["exif"]["camera_names"]),
        "lens": row["lens"],
        "focal": round(row["focal"]) if row["focal"] else None,
        "aperture": row["fnumber"],
        "shutter": shutter(row["exposure"]),
        "iso": row["iso"],
    }
    return {
        "id": row["public_id"],
        "slug": slugify(title),
        "title": title,
        "caption": (row["caption"] or row["src_caption"] or "").strip() or None,
        "album": row["album"],
        "taken": row["taken"][:10] if row["taken"] else None,
        "width": b["width"],
        "height": b["height"],
        "base": f"{cfg['r2']['prefix']}/{row['public_id']}/{b['hash']}",
        "widths": b["widths"],
        "formats": b["formats"],
        "lqip": b["lqip"],
        "color": b["color"],
        "alt": row["alt"] or title,
        "exif": {k: v for k, v in exif.items() if v is not None},
        "wallpapers": b["wallpapers"],
        "og": b["og"],
        "original": b["original"],
        "license": cfg["privacy"]["license"],
        "tags": tags,
    }


def build(con: sqlite3.Connection, cfg) -> tuple[list[dict], list[dict]]:
    rows = con.execute(
        "SELECT * FROM photos WHERE status = 'picked' AND missing = 0 AND build IS NOT NULL "
        "ORDER BY taken DESC, path"
    ).fetchall()
    photos = [photo_entry(r, cfg) for r in rows]
    albums: dict[str, dict] = {}
    for r, p in zip(rows, photos):
        a = albums.setdefault(r["album"], {
            "id": r["album"], "title": r["album_title"], "year": r["year"], "count": 0, "cover": p["id"],
        })
        a["count"] += 1
    ordered = sorted(albums.values(), key=lambda a: (a["year"] or "", a["title"]), reverse=True)
    return photos, ordered


def add_unknown(photos: list[dict], albums: list[dict], live_photos: list[dict], live_albums: list[dict],
                known: set[str]) -> tuple[list[dict], list[dict], list[dict]]:
    """Carry over live entries whose id is not in `known` (published by something other than this database).

    Entries are kept exactly as they are. Returns (all photos, all albums, the kept entries).
    """
    kept = [p for p in live_photos if p["id"] not in known]
    if not kept:
        return photos, albums, []
    merged = {a["id"]: dict(a) for a in albums}
    live = {a["id"]: a for a in live_albums}
    kept_ids = {p["id"] for p in kept}
    for p in kept:
        a = merged.get(p["album"])
        if a is None:
            a = dict(live.get(p["album"]) or {"id": p["album"], "title": p["title"], "year": (p.get("taken") or "")[:4] or None})
            a["count"] = 0
            if a.get("cover") not in kept_ids:  # the old cover may be a photo that is no longer published
                a["cover"] = p["id"]
            merged[p["album"]] = a
        a["count"] += 1
    # Both sorts are stable, so this database's own order is unchanged.
    every = sorted([*photos, *kept], key=lambda p: p.get("taken") or "", reverse=True)
    ordered = sorted(merged.values(), key=lambda a: (a["year"] or "", a["title"]), reverse=True)
    return every, ordered, kept


REQUIRED = {
    "id": str, "slug": str, "title": str, "album": str, "width": int, "height": int, "base": str,
    "widths": list, "formats": list, "lqip": str, "color": str, "alt": str, "exif": dict,
    "wallpapers": dict, "original": dict, "license": str, "tags": list,
}


def validate(photos: list[dict], albums: list[dict]) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    album_ids = {a["id"] for a in albums}
    for p in photos:
        pid = p.get("id", "?")
        for key, typ in REQUIRED.items():
            if not isinstance(p.get(key), typ):
                errors.append(f"{pid}: {key} missing or not {typ.__name__}")
        if pid in seen:
            errors.append(f"{pid}: duplicate id")
        seen.add(pid)
        if p.get("album") not in album_ids:
            errors.append(f"{pid}: album {p.get('album')!r} not in albums.json")
        if not p.get("widths"):
            errors.append(f"{pid}: no web sizes")
    return errors


def write(photos: list[dict], albums: list[dict], folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    pp, ap = folder / "photos.json", folder / "albums.json"
    # One record per line keeps git diffs readable when a photo is added or changed.
    for path, items in ((pp, photos), (ap, albums)):
        body = ",\n".join(json.dumps(i, ensure_ascii=False, separators=(",", ":")) for i in items)
        path.write_text(f"[\n{body}\n]\n" if items else "[]\n", encoding="utf-8")
    return pp, ap
