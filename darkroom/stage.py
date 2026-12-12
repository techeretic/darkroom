"""Copy candidate photos (no visible people) to a local staging folder for upload planning.

Sets:
  animals            no people at all, an animal is the in-focus subject
  no-people          no people at all, no animal subject (landscapes, cities, night sky…)
  background-people  people only in the background
Every set also needs a clean face check: no face >= 32 px anywhere (catches people the detector missed).

Sources are only read. Layout: <dest>/<set>/<album>/<file>, plus staging.csv and README.md.
"""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from . import db
from .curate import analysis_by_photo
from .util import human_bytes, slugify

SETS = ("animals", "no-people", "background-people")


def classify(a) -> str | None:
    if a["faces_visible"] != 0:  # unchecked (None) or a face was found anywhere in the frame
        return None
    if a["people"] == 0:
        return "animals" if a["animal_role"] == "subject" else "no-people"
    if a["people_role"] == "background" and a["faces_visible"] == 0:
        return "background-people"
    return None


def plan(con, sets=SETS, album: str | None = None) -> tuple[list[dict], dict]:
    from fnmatch import fnmatch

    found = analysis_by_photo(con)
    items, skipped = [], Counter()
    for r in con.execute("SELECT * FROM photos WHERE missing = 0 ORDER BY album, taken, path"):
        if album and not fnmatch(r["album"], album):
            continue
        a = found.get(r["id"])
        if r["status"] == "rejected":
            skipped["rejected"] += 1
            continue
        if a is None:
            skipped["not analysed"] += 1
            continue
        if a["people_role"] == "subject":
            skipped["a person is the subject"] += 1
            continue
        if a["faces_visible"] is None:
            skipped["not face-checked (run analyze --faces)"] += 1
            continue
        s = classify(a)
        if s is None:
            skipped["a face is visible (incl. people the detector missed)"] += 1
            continue
        if s not in sets:
            continue
        items.append({"row": r, "analysis": a, "set": s})
    return items, dict(skipped)


def _dest_names(items: list[dict], dest: Path) -> None:
    taken: dict[Path, str] = {}
    for it in items:
        r = it["row"]
        folder = dest / it["set"] / r["album"]
        name = PurePosixPath(r["path"]).name
        target = folder / name
        source = f"{r['root']}/{r['path']}"
        if taken.get(target, source) != source:  # same file name from two folders of one album
            p = PurePosixPath(name)
            target = folder / f"{p.stem}__{slugify(PurePosixPath(r['path']).parent.name)}{p.suffix}"
        taken[target] = source
        it["target"] = target


def copy(items: list[dict], dest: Path, jobs: int = 4, on_done=None) -> dict:
    _dest_names(items, dest)
    stats = {"copied": 0, "skipped": 0, "bytes": 0, "errors": []}

    def one(it):
        r = it["row"]
        src = Path(r["root"]) / r["path"]
        t = it["target"]
        try:
            if t.exists() and t.stat().st_size == r["size"]:
                return it, "skipped", None
            t.parent.mkdir(parents=True, exist_ok=True)
            tmp = t.with_name(t.name + ".part")
            shutil.copy2(src, tmp)
            tmp.rename(t)
            return it, "copied", None
        except OSError as e:
            return it, None, e

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for it, what, err in pool.map(one, items):
            if err is not None:
                stats["errors"].append((it["row"]["path"], str(err)))
            else:
                stats[what] += 1
                stats["bytes"] += it["row"]["size"] if what == "copied" else 0
            if on_done:
                on_done()
    return stats


def write_index(items: list[dict], skipped: dict, dest: Path) -> tuple[Path, Path]:
    dest.mkdir(parents=True, exist_ok=True)
    csv_path = dest / "staging.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["set", "album", "album_title", "staged_path", "source_path", "taken", "width", "height", "bytes",
                    "people", "animals", "species", "scenes", "source_has_gps", "status"])
        for it in items:
            r, a = it["row"], it["analysis"]
            w.writerow([
                it["set"], r["album"], r["album_title"], str(it["target"].relative_to(dest)), f"{r['root']}/{r['path']}",
                (r["taken"] or "")[:10], r["width"], r["height"], r["size"], a["people"], a["animals"],
                "; ".join(s["name"] for s in json.loads(a["species"] or "[]")),
                "; ".join(s["name"] for s in json.loads(a["scenes"] or "[]")),
                r["has_gps"], r["status"],
            ])
    by_set = Counter(it["set"] for it in items)
    size_by_set = Counter()
    for it in items:
        size_by_set[it["set"]] += it["row"]["size"]
    albums = Counter((it["set"], it["row"]["album"]) for it in items)
    species = Counter(s["name"] for it in items if it["set"] == "animals"
                      for s in json.loads(it["analysis"]["species"] or "[]"))
    lines = [
        "# Photo staging for R2 upload planning", "",
        f"Generated by `darkroom stage` on {db.now()[:10]}. Copies of the source exports (read-only originals on the NAS);",
        "**metadata is untouched here** — GPS and serials are only stripped by `darkroom build`. Do not upload these files directly.", "",
        "## Selection rule", "",
        "- `animals/` — no person detected anywhere; an animal is the in-focus subject.",
        "- `no-people/` — no person detected anywhere; no animal subject.",
        "- `background-people/` — people only small or out of focus.",
        "- Every staged photo passed a YuNet face check (whole frame + each person cropped from the original):",
        "  no face of 32 px or more anywhere (people facing away, distant hikers and crowds pass).",
        "- Never staged: photos with a person as the in-focus subject, photos with a visible face, rejected photos.", "",
        "## Totals", "", "| set | photos | size |", "|---|---:|---:|",
        *[f"| {s} | {by_set[s]} | {human_bytes(size_by_set[s])} |" for s in SETS if by_set[s]],
        f"| **all** | **{len(items)}** | **{human_bytes(sum(size_by_set.values()))}** |", "",
        "## Not staged", "", "| reason | photos |", "|---|---:|",
        *[f"| {k} | {v} |" for k, v in sorted(skipped.items(), key=lambda kv: -kv[1])], "",
        "## Top species (animals set)", "", "| species | photos |", "|---|---:|",
        *[f"| {k} | {v} |" for k, v in species.most_common(25)], "",
        "## Albums", "", "| set | album | photos |", "|---|---|---:|",
        *[f"| {s} | {a} | {n} |" for (s, a), n in sorted(albums.items())], "",
        "Full per-photo list: `staging.csv`.",
    ]
    readme = dest / "README.md"
    readme.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return csv_path, readme
