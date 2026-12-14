"""Choose which photos get published: select, pick, reject, annotate."""

from __future__ import annotations

import json
import sqlite3
from fnmatch import fnmatch

from .util import new_id


CATEGORIES = ("people", "animals", "people+animals", "scene")
PEOPLE = ("none", "any", "background", "subject", "hidden")


class SelectError(Exception):
    pass


def analysis_by_photo(con: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    from .analyze_version import FACE_VERSION

    return {a["photo_id"]: a for a in con.execute(
        "SELECT a.*, CASE WHEN f.version = ? THEN f.visible END AS faces_visible "
        "FROM analysis a LEFT JOIN faces f ON f.photo_id = a.photo_id", (FACE_VERSION,))}


def no_visible_people(a) -> bool:
    """No person as subject and a clean face check over the whole frame (needs analyze --faces)."""
    return a["faces_visible"] == 0 and a["people_role"] != "subject"


def _content_match(a, category, people, species, scene) -> bool:
    if a is None:
        return False
    if category and a["category"] != category:
        return False
    if people == "none" and a["people"] != 0:
        return False
    if people == "any" and a["people"] == 0:
        return False
    if people in ("background", "subject") and a["people_role"] != people:
        return False
    if people == "hidden" and not no_visible_people(a):
        return False
    if species:
        needle = species.lower()
        if not any(needle in s["name"].lower() or needle in (s.get("group") or "").lower()
                   for s in json.loads(a["species"] or "[]")):
            return False
    if scene:  # "sunset|aurora" matches either
        needles = [n.strip().lower() for n in scene.split("|") if n.strip()]
        if not any(n in s["name"].lower() for s in json.loads(a["scenes"] or "[]") for n in needles):
            return False
    return True


def people_subjects(con: sqlite3.Connection, rows: list[sqlite3.Row]) -> tuple[list, list, list]:
    """Split rows into (people are the subject, safe, not analysed yet)."""
    found = analysis_by_photo(con)
    held, ok, unknown = [], [], []
    for r in rows:
        a = found.get(r["id"])
        (unknown if a is None else held if a["people_role"] == "subject" else ok).append(r)
    return held, ok, unknown


def select(
    con: sqlite3.Connection,
    patterns: tuple[str, ...] = (),
    album: str | None = None,
    status: str | None = None,
    lr_pick: bool = False,
    lr_rating: int | None = None,
    lr_collection: str | None = None,
    lr_keyword: str | None = None,
    category: str | None = None,
    people: str | None = None,
    species: str | None = None,
    scene: str | None = None,
    best_of_group: bool = False,
    min_score: float | None = None,
    cfg=None,
    on_layout=None,
    require_filter: bool = True,
) -> list[sqlite3.Row]:
    """Rows matching every given filter. Patterns are globs on the root-relative path or public ids.

    Content filters (need `darkroom analyze` first; unanalysed photos never match them):
      category  people | animals | people+animals | scene
      people    none | any | background | subject | hidden (none, or background with no visible face)
      species   substring of a species or its group ("eagle", "bird", "insect")
      scene     substring of a scene tag ("sunset", "night sky"); "a|b" matches either
    Culling filters (need `darkroom analyze`; no GPU):
      best_of_group  drop the non-keepers of each burst / near-duplicate group (needs cfg)
      min_score      aesthetic score at least this (about 1-10; most photos are 4.5-6.5)
    """
    content = category or people or species or scene
    if best_of_group and cfg is None:
        raise SelectError("best_of_group needs the config")
    if require_filter and not (patterns or album or lr_pick or lr_rating or lr_collection or lr_keyword or content
                               or best_of_group or min_score is not None):
        raise SelectError("give at least one of: PATTERN, --album, --lr-*, --category, --people, --species, --scene")
    if category and category not in CATEGORIES:
        raise SelectError(f"--category must be one of {', '.join(CATEGORIES)}")
    if people and people not in PEOPLE:
        raise SelectError(f"--people must be one of {', '.join(PEOPLE)}")
    rows = con.execute("SELECT * FROM photos WHERE missing = 0 ORDER BY taken, path").fetchall()
    found = analysis_by_photo(con) if content else {}
    out = []
    for r in rows:
        if status and r["status"] != status:
            continue
        if album and not fnmatch(r["album"], album):
            continue
        if patterns and not any(fnmatch(r["path"], p) or r["public_id"] == p for p in patterns):
            continue
        if lr_pick and r["lr_pick"] != 1:
            continue
        if lr_rating and (r["lr_rating"] or 0) < lr_rating:
            continue
        if lr_collection and lr_collection.lower() not in (r["lr_collections"] or "").lower().split("|"):
            continue
        if lr_keyword and lr_keyword.lower() not in (r["lr_keywords"] or "").lower().split("|"):
            continue
        if content and not _content_match(found.get(r["id"]), category, people, species, scene):
            continue
        out.append(r)
    if min_score is not None:
        from .aesthetic import scores

        sc = scores(con)
        out = [r for r in out if sc.get(r["id"], float("-inf")) >= min_score]
    if best_of_group and out:
        from .similar import find_groups, membership

        groups = membership(find_groups(con, cfg, album=album, on_layout=on_layout))
        out = [r for r in out if r["id"] not in groups or groups[r["id"]].keeper == r["id"]]
    return out


def set_status(con: sqlite3.Connection, rows: list[sqlite3.Row], status: str) -> int:
    taken = {r[0] for r in con.execute("SELECT public_id FROM photos WHERE public_id IS NOT NULL")}
    changed = 0
    for r in rows:
        pid = r["public_id"]
        if status == "picked" and not pid:
            pid = new_id()
            while pid in taken:
                pid = new_id()
            taken.add(pid)
        if r["status"] != status or pid != r["public_id"]:
            con.execute("UPDATE photos SET status = ?, public_id = ? WHERE id = ?", (status, pid, r["id"]))
            changed += 1
    con.commit()
    return changed


def annotate(
    con: sqlite3.Connection,
    row: sqlite3.Row,
    title: str | None = None,
    caption: str | None = None,
    alt: str | None = None,
    tags: list[str] | None = None,
    focus: tuple[float, float] | None = None,
    clear_focus: bool = False,
) -> None:
    fields: dict[str, object] = {}
    if title is not None:
        fields["title"] = title or None
    if caption is not None:
        fields["caption"] = caption or None
    if alt is not None:
        fields["alt"] = alt or None
    if tags is not None:
        fields["tags"] = json.dumps(tags) if tags else None
    if focus is not None:
        fx, fy = focus
        if not (0 <= fx <= 1 and 0 <= fy <= 1):
            raise SelectError("focus must be two numbers between 0 and 1, e.g. 0.3,0.6")
        fields["focus_x"], fields["focus_y"] = fx, fy
    if clear_focus:
        fields["focus_x"] = fields["focus_y"] = None
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    con.execute(f"UPDATE photos SET {sets} WHERE id = ?", (*fields.values(), row["id"]))
    con.commit()
