"""Group bursts and near-duplicates, and suggest one keeper per group.

Uses only what `darkroom analyze` already stored (CLIP embeddings, sharpness, detections), so it
needs no GPU and runs in under a second. Groups never cross albums.

  versions   exports of the same camera frame (DSC01234.jpg, DSC01234-Enhanced-NR.jpg,
             DSC01234-HDR-2.jpg), or of the same raw file: always one group
  burst      same camera, at most `burst_gap_s` apart and at least `burst_sim` similar
  near-dup   at least `dup_sim` similar, whenever they were taken
  copy       the same export saved into two album folders (same file name, camera and capture
             second). The twin in the larger album is the original; the copy joins its group.
             This is the only rule that crosses albums.

CLIP similarity says "same kind of picture", which is not enough in a homogeneous place (every
frame in a slot canyon is orange rock at 0.97+). So burst and near-dup pairs must also share an
orientation and a layout: the correlation of 32x32 greyscale thumbnails, brightness-normalised so
an HDR and a plain export of one frame still match, must be at least `layout_min`. Layouts are
read from the sources once (about 0.2 s a photo, only for photos with a CLIP match) and cached.

Groups use complete linkage: a photo joins a group only if it is a burst or near-dup match for
*every* member, so a slow pan or a canyon full of similar rock does not chain into one big group.

Keeper: among the frames whose subject is at least `keeper_sharp` of the group's sharpest, the one
with the highest aesthetic score. A frame you already picked always wins. Nothing is rejected.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from .aesthetic import embeddings, score_matrix


@dataclass
class Group:
    id: str
    album: str
    members: list[int]  # photo ids, in capture order
    keeper: int
    reasons: set[str] = field(default_factory=set)


def _time(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def subject_sharpness(arow) -> float:
    """Absolute sharpness of the subject (the frame's sharpest region when there is no subject)."""
    frame = arow["sharpness"] or 0.0
    rel = [d["sharp_rel"] for d in json.loads(arow["detections"] or "[]") if d.get("role") == "subject"]
    return frame * max(rel) if rel else frame


_FRAME = re.compile(r"^(?=.*[A-Za-z_])[A-Za-z0-9_]*\d{3,}$")  # a counter with a letter or _, never a date
VERSION_GAP_S = 60  # versions of one frame share its capture time (HDR / pano merges: the first frame's)


def frame_key(path: str) -> str | None:
    """Camera frame id: the file name up to the first '-', if it looks like a camera counter.

    'DSC01234-Enhanced-NR.jpg' -> 'DSC01234', 'A1_02754-HDR.jpg' -> 'A1_02754'. Names like
    '2023-05-01 12.34.56.jpg' give None, so date-named files never count as versions of each other.
    """
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].split("-", 1)[0]
    return stem.upper() if _FRAME.match(stem) else None


LAYOUT = 32


def layout(src: Path) -> np.ndarray:
    import pyvips

    im = pyvips.Image.thumbnail(str(src), LAYOUT, height=LAYOUT, size="force").colourspace("b-w")
    a = np.ndarray(buffer=im.extract_band(0).write_to_memory(), dtype=np.uint8, shape=(LAYOUT, LAYOUT))
    a = a.astype(np.float32).ravel()
    a -= a.mean()
    return a / (np.linalg.norm(a) + 1e-6)


def layouts(con, rows, workers: int = 8, on_done=None) -> dict[int, np.ndarray]:
    """photo id -> layout vector, reading (and caching) the ones that are missing or stale."""
    have = {r["photo_id"]: r for r in con.execute("SELECT * FROM layouts")}
    out, todo = {}, []
    for r in rows:
        h = have.get(r["id"])
        if h and h["src_size"] == r["size"] and h["src_mtime"] == r["mtime"]:
            out[r["id"]] = np.frombuffer(h["vec"], dtype=np.float16).astype(np.float32)
        else:
            todo.append(r)
    if todo:
        from concurrent.futures import ThreadPoolExecutor

        def one(r):
            try:
                return r, layout(Path(r["root"]) / r["path"])
            except Exception:  # unreadable source: no layout, so it never joins a burst or near-dup
                return r, None

        with ThreadPoolExecutor(workers) as pool:
            for k, (r, v) in enumerate(pool.map(one, todo), 1):
                if v is not None:
                    out[r["id"]] = v
                    con.execute("INSERT OR REPLACE INTO layouts VALUES (?, ?, ?, ?)",
                                (r["id"], r["size"], r["mtime"], v.astype(np.float16).tobytes()))
                if k % 200 == 0:
                    con.commit()
                if on_done:
                    on_done(k, len(todo))
        con.commit()
    return out


class _DSU:
    def __init__(self, items):
        self.p = {i: i for i in items}

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def copies(photos) -> dict[int, int]:
    """copy photo id -> original photo id, for exports saved into more than one album folder."""
    size = defaultdict(int)
    by_key = defaultdict(list)
    for r in photos:
        size[r["album"]] += 1
        if r["taken"]:
            by_key[(r["model"], r["taken"], r["path"].rsplit("/", 1)[-1].lower())].append(r)
    out = {}
    for rows in by_key.values():
        if len({r["album"] for r in rows}) < 2:
            continue
        orig = max(rows, key=lambda r: (size[r["album"]], r["album"] < rows[0]["album"], -r["id"]))
        for r in rows:
            if r["album"] != orig["album"]:
                out[r["id"]] = orig["id"]
    return out


def find_groups(con, cfg, album: str | None = None, on_layout=None) -> list[Group]:
    """All groups, or (with album, a glob) those with a member in a matching album."""
    c = cfg["cull"]
    from fnmatch import fnmatch

    every = con.execute(
        "SELECT id, root, path, size, mtime, width, height, album, folder, model, taken, raw_name, status FROM photos "
        "WHERE missing = 0 ORDER BY album, taken, path").fetchall()
    copy_of = copies(every)
    photos = [r for r in every if r["id"] not in copy_of]
    ids, X = embeddings(con, [r["id"] for r in photos])
    row_of = {i: k for k, i in enumerate(ids)}
    aes = dict(zip(ids, score_matrix(X).tolist())) if ids else {}
    an = {r["photo_id"]: r for r in con.execute("SELECT photo_id, sharpness, detections FROM analysis")}
    by_album = defaultdict(list)
    for r in photos:
        if r["id"] in row_of:
            by_album[r["album"]].append(r)

    # layouts only for photos with at least one CLIP match in their album
    need = []
    for rows in by_album.values():
        V = X[[row_of[r["id"]] for r in rows]]
        S = V @ V.T
        np.fill_diagonal(S, 0)
        need += [r for r, m in zip(rows, S.max(axis=1) >= min(c["burst_sim"], c["dup_sim"])) if m]
    lay = layouts(con, need, on_done=on_layout)

    groups: list[Group] = []
    for alb, rows in by_album.items():
        dsu = _DSU([r["id"] for r in rows])
        n = len(rows)
        V = X[[row_of[r["id"]] for r in rows]]
        S = V @ V.T
        times = [_time(r["taken"]) for r in rows]
        why: dict[int, set[str]] = defaultdict(set)
        # versions of one frame: forced together
        first: dict[tuple, int] = {}
        for k, r in enumerate(rows):
            fk = frame_key(r["path"])
            for key in {("raw", r["raw_name"]) if r["raw_name"] else None,
                        ("frame", r["model"], r["folder"], fk) if fk else None} - {None}:
                j = first.setdefault(key, k)
                if j == k or not (times[j] and times[k]) \
                        or abs((times[k] - times[j]).total_seconds()) > VERSION_GAP_S:
                    continue
                dsu.union(rows[j]["id"], r["id"])
                why[rows[j]["id"]].add("versions")
        # burst / near-dup edges, merged greedily (most similar first) under complete linkage
        ok = S >= c["dup_sim"]
        for i in range(n):
            for j in range(i + 1, n):
                if not ok[i, j] and rows[i]["model"] == rows[j]["model"] and times[i] and times[j] \
                        and abs((times[j] - times[i]).total_seconds()) <= c["burst_gap_s"] and S[i, j] >= c["burst_sim"]:
                    ok[i, j] = ok[j, i] = True
        portrait = [(r["height"] or 0) > (r["width"] or 0) for r in rows]
        for i, j in zip(*np.nonzero(np.triu(ok, k=1))):
            li, lj = lay.get(rows[i]["id"]), lay.get(rows[j]["id"])
            if portrait[i] != portrait[j] or li is None or lj is None or float(li @ lj) < c["layout_min"]:
                ok[i, j] = ok[j, i] = False
        members_of = {r["id"]: [k] for k, r in enumerate(rows)}
        for k in range(n):  # seed with the forced version groups
            root = dsu.find(rows[k]["id"])
            if root != rows[k]["id"]:
                members_of[root].append(k)
                members_of.pop(rows[k]["id"], None)
        ii, jj = np.nonzero(np.triu(ok, k=1))
        for i, j in sorted(zip(ii.tolist(), jj.tolist()), key=lambda e: -S[e[0], e[1]]):
            ra, rb = dsu.find(rows[i]["id"]), dsu.find(rows[j]["id"])
            if ra == rb:
                continue
            A, B = members_of[ra], members_of[rb]
            if not ok[np.ix_(A, B)].all():
                continue
            dsu.union(ra, rb)
            root = dsu.find(ra)
            members_of[root] = A + B
            members_of.pop(rb if root == ra else ra, None)
            why[root].add("near-dup" if S[i, j] >= c["dup_sim"] else "burst")
        members = defaultdict(list)
        for r in rows:
            members[dsu.find(r["id"])].append(r)
        for root, mem in members.items():
            if len(mem) < 2:
                continue
            mids = [m["id"] for m in mem]
            sharp = {i: subject_sharpness(an[i]) if i in an else 0.0 for i in mids}
            best = max(sharp.values()) or 1.0
            picked = [m["id"] for m in mem if m["status"] == "picked"]
            ok = [i for i in mids if sharp[i] >= c["keeper_sharp"] * best] or mids
            keeper = picked[0] if picked else max(ok, key=lambda i: aes.get(i, 0.0))
            reasons = set().union(*(why.get(i, set()) for i in mids))
            groups.append(Group(id=f"g{root}", album=alb, members=mids, keeper=keeper, reasons=reasons))
    # attach copies to their original's group
    by_member = {m: g for g in groups for m in g.members}
    info = {r["id"]: r for r in every}
    for cp, orig in sorted(copy_of.items()):
        g = by_member.get(orig)
        if g is None:
            g = Group(id=f"g{orig}", album=info[orig]["album"], members=[orig], keeper=orig)
            groups.append(g)
            by_member[orig] = g
        g.members.append(cp)
        g.reasons.add("copy")
        by_member[cp] = g
        if info[cp]["status"] == "picked" and info[g.keeper]["status"] != "picked":
            g.keeper = cp
    if album:
        groups = [g for g in groups if any(fnmatch(info[m]["album"], album) for m in g.members)]
    groups.sort(key=lambda g: (g.album, g.members[0]))
    return groups


def find_repeats(con, cfg, rows) -> list[Group]:
    """Repeats among `rows` (usually the published photos): the same scene shot again, perhaps on
    another day. Looser than burst / near-dup and meant for a person to review, never to reject on
    its own: same album, CLIP similarity >= `repeat_sim` and layout >= `repeat_layout` between every
    two members (complete linkage). The suggested keeper is the usual one: sharp enough, then the
    best aesthetic score."""
    c = cfg["cull"]
    ids, X = embeddings(con, [r["id"] for r in rows])
    row_of = {i: k for k, i in enumerate(ids)}
    aes = dict(zip(ids, score_matrix(X).tolist())) if ids else {}
    an = {r["photo_id"]: r for r in con.execute("SELECT photo_id, sharpness, detections FROM analysis")}
    lay = layouts(con, [r for r in rows if r["id"] in row_of])
    by_album = defaultdict(list)
    for r in rows:
        if r["id"] in row_of and r["id"] in lay:
            by_album[r["album"]].append(r)
    groups: list[Group] = []
    for alb, rs in by_album.items():
        n = len(rs)
        if n < 2:
            continue
        V = X[[row_of[r["id"]] for r in rs]]
        S = V @ V.T
        L = np.stack([lay[r["id"]] for r in rs])
        ok = (S >= c["repeat_sim"]) & ((L @ L.T) >= c["repeat_layout"])
        np.fill_diagonal(ok, False)
        members = {k: [k] for k in range(n)}
        where = list(range(n))
        ii, jj = np.nonzero(np.triu(ok, k=1))
        for i, j in sorted(zip(ii.tolist(), jj.tolist()), key=lambda e: -S[e[0], e[1]]):
            a, b = where[i], where[j]
            if a == b or not ok[np.ix_(members[a], members[b])].all():
                continue
            members[a] += members.pop(b)
            for k in members[a]:
                where[k] = a
        for mem in members.values():
            if len(mem) < 2:
                continue
            mids = [rs[k]["id"] for k in sorted(mem, key=lambda k: (rs[k]["taken"] or "", rs[k]["id"]))]
            sharp = {i: subject_sharpness(an[i]) if i in an else 0.0 for i in mids}
            best = max(sharp.values()) or 1.0
            cand = [i for i in mids if sharp[i] >= c["keeper_sharp"] * best] or mids
            keeper = max(cand, key=lambda i: aes.get(i, 0.0))
            groups.append(Group(id=f"r{mids[0]}", album=alb, members=mids, keeper=keeper, reasons={"repeat"}))
    groups.sort(key=lambda g: (g.album, g.members[0]))
    return groups


def membership(groups: list[Group]) -> dict[int, Group]:
    return {m: g for g in groups for m in g.members}
