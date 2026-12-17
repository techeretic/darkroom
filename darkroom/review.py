"""Review rounds: pick a selection (a preset or filters), catch up on any missing analysis, render it with the
publish pipeline and look over it on a local screen. Each round keeps its own photos and gallery, so starting a
new round never replaces one that is still open. Keep / skip decisions are stored on the photos themselves."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from . import aesthetic, curate, db

# Filters a preset may set: the same names as curate.select's keyword arguments.
FILTERS = ("album", "category", "people", "species", "scene", "best_of_group", "min_score", "lr_pick", "lr_rating",
           "lr_collection", "lr_keyword")

LANDSCAPE_SCENES = ("mountain landscape|lake|river|waterfall|beach|ocean waves|coastline cliffs|forest|desert|canyon|"
                    "snowy landscape|glacier|meadow|farm fields|night sky|milky way|aurora|sunset|sunrise|fog|storm")

PRESETS: dict[str, dict] = {
    "best": {"people": "hidden", "best_of_group": True, "min_score": 6.0},
    "animals": {"category": "animals", "people": "hidden", "best_of_group": True},
    "landscapes": {"category": "scene", "scene": LANDSCAPE_SCENES, "best_of_group": True, "min_score": 5.8},
    "no-people": {"people": "hidden", "best_of_group": True},
}
PRESET_HELP = {
    "best": "no visible people, best frame of each burst, aesthetic score 6.0 and up",
    "animals": "animals with no visible people, best frame of each burst",
    "landscapes": "no people or animals, a landscape-type scene, best frame of each burst, score 5.8 and up",
    "no-people": "anything with no visible people, best frame of each burst",
    "captions": "photos with an open caption draft: edit it, then Approve (goes live on the next publish) or Reject",
    "tags": "photos with an open tag suggestion: add or remove tags, then Approve (goes live on the next publish)",
}


class ReviewError(Exception):
    pass


def presets(cfg) -> dict[str, dict]:
    out = dict(PRESETS)
    for name, f in (cfg["review"]["presets"] or {}).items():
        bad = [k for k in f if k not in FILTERS]
        if bad:
            raise ReviewError(f"preset {name!r}: unknown filter {bad[0]!r} (use {', '.join(FILTERS)})")
        out[name] = dict(f)
    return out


def review_dir(cfg) -> Path:
    d = cfg["review"]["dir"]
    return cfg.path(d) if d else cfg.state_dir / "review"


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not s:
        raise ReviewError("a round needs a name with letters or digits")
    return s[:60]


def cap(con: sqlite3.Connection, rows: list[sqlite3.Row], most: int) -> tuple[list[sqlite3.Row], int]:
    """Keep the `most` best-scoring rows (a round renders every photo in full). Returns (rows, how many left out)."""
    if len(rows) <= most:
        return rows, 0
    sc = aesthetic.scores(con)
    keep = {r["id"] for r in sorted(rows, key=lambda r: (-sc.get(r["id"], 0.0), r["id"]))[:most]}
    return [r for r in rows if r["id"] in keep], len(rows) - most


def needs_analysis(filters: dict) -> bool:
    return any(filters.get(k) for k in ("category", "people", "species", "scene", "best_of_group")) \
        or filters.get("min_score") is not None


# --- rounds -----------------------------------------------------------------------------------------------------

def save_round(con: sqlite3.Connection, name: str, preset: str | None, filters: dict, ids: list[int]) -> None:
    """Create a round, or add new photos to one with the same name (photos already in it stay)."""
    now = db.now()
    con.execute("INSERT INTO rounds (name, preset, filters, created, updated) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET preset = excluded.preset, filters = excluded.filters, "
                "updated = excluded.updated", (name, preset, json.dumps(filters, sort_keys=True), now, now))
    con.executemany("INSERT OR IGNORE INTO round_photos (round, photo_id) VALUES (?, ?)", [(name, i) for i in ids])
    con.commit()


def get_round(con: sqlite3.Connection, name: str) -> tuple[sqlite3.Row, list[sqlite3.Row]]:
    r = con.execute("SELECT * FROM rounds WHERE name = ?", (name,)).fetchone()
    if r is None:
        raise ReviewError(f"no round called {name!r}; `darkroom review --list` shows them")
    rows = con.execute("SELECT p.* FROM photos p JOIN round_photos rp ON rp.photo_id = p.id "
                       "WHERE rp.round = ? AND p.missing = 0 ORDER BY p.taken, p.path", (name,)).fetchall()
    return r, rows


def list_rounds(con: sqlite3.Connection) -> list[dict]:
    q = ("SELECT r.name, r.preset, r.created, r.updated, count(p.id) n, sum(p.status = 'picked') kept, "
         "sum(p.status = 'rejected') skipped, sum(p.status = 'new') open FROM rounds r "
         "LEFT JOIN round_photos rp ON rp.round = r.name LEFT JOIN photos p ON p.id = rp.photo_id "
         "GROUP BY r.name ORDER BY r.created DESC")
    return [dict(r) for r in con.execute(q)]


def log_mark(con: sqlite3.Connection, round_name: str, photo_id: int, status: str) -> None:
    con.execute("INSERT INTO marks (round, photo_id, status, at) VALUES (?, ?, ?, ?)",
                (round_name, photo_id, status, db.now()))
    con.commit()


# --- why each photo is here -------------------------------------------------------------------------------------

def explain(con: sqlite3.Connection, cfg, rows: list[sqlite3.Row], groups: dict | None = None) -> dict[int, dict]:
    """Per photo: short reasons it matched and privacy flags worth a second look. Never decides anything."""
    found = curate.analysis_by_photo(con)
    scores = aesthetic.scores(con)
    out: dict[int, dict] = {}
    for r in rows:
        a = found.get(r["id"])
        why, flags = [], []
        if a is None:
            flags.append("not analysed: people and content unknown")
        else:
            species = [s for s in json.loads(a["species"] or "[]") if isinstance(s, dict) and s.get("name")]
            if a["category"] == "animals" or species:
                names = ", ".join(sorted({s["name"] for s in species})[:3])
                why.append(f"animal{'s' if a['animals'] > 1 else ''}" + (f": {names}" if names else ""))
            scenes = [s["name"] for s in json.loads(a["scenes"] or "[]") if isinstance(s, dict)][:2]
            if scenes:
                why.append("scene: " + ", ".join(scenes))
            if a["people_role"] == "subject":
                flags.append("a person is the subject")
            elif a["people"]:
                if a["faces_visible"] is None:
                    flags.append(f"{a['people']} background {'person' if a['people'] == 1 else 'people'}, "
                                 "faces not checked")
                elif a["faces_visible"]:
                    flags.append(f"{a['faces_visible']} visible face(s) in the background")
                else:
                    why.append("people only far in the background, no visible face")
            else:
                why.append("no people")
        if scores.get(r["id"]) is not None:
            why.append(f"aesthetic score {scores[r['id']]:.2f}")
        if groups and r["id"] in groups:
            g = groups[r["id"]]
            why.append(f"best of {len(g.members)} similar frames" if g.keeper == r["id"]
                       else f"one of {len(g.members)} similar frames")
        if r["public_id"] and r["pushed_at"]:
            why.append("already published")
        out[r["id"]] = {"why": why, "flags": flags}
    return out


# --- publishing from the screen ---------------------------------------------------------------------------------

class Publisher:
    """Two steps, both started from the review screen: prepare (render picks, work out the upload and the
    deletions, change nothing remote) and run (only with the token prepare returned, so a stale summary can't be
    published). Runs on its own database connection in a background thread; `state` is polled by the screen."""

    def __init__(self, cfg, client_factory=None, jobs: int | None = None):
        import threading

        from . import push

        self.cfg, self.jobs = cfg, jobs
        self.client_factory = client_factory or (lambda: push.client(cfg))
        self.lock = threading.Lock()
        self.state: dict = {"phase": "idle"}
        self._prep = None
        self._token = None

    def _set(self, **kw) -> None:
        with self.lock:
            self.state = {**self.state, **kw}

    def busy(self) -> bool:
        return self.state.get("phase") in ("preparing", "publishing")

    def start(self, step: str, token: str | None = None) -> dict:
        import threading

        with self.lock:
            if self.state.get("phase") in ("preparing", "publishing"):
                raise ReviewError("already working; wait for it to finish")
            if step == "run" and (self._prep is None or token != self._token):
                raise ReviewError("prepare again: the summary you confirmed is out of date")
            self.state = {"phase": "preparing" if step == "prepare" else "publishing"}
        target = self._prepare if step == "prepare" else self._run
        threading.Thread(target=self._guard, args=(target,), daemon=True).start()
        return self.state

    def _guard(self, fn) -> None:
        try:
            fn()
        except Exception as e:  # shown on the screen; nothing after a failure is published (manifest goes last)
            self._prep, self._token = None, None
            self._set(phase="error", error=str(e))

    def _prepare(self) -> None:
        import secrets

        from . import push, render

        con = db.connect(self.cfg.db_path)
        try:
            picked = con.execute("SELECT * FROM photos WHERE status = 'picked' AND missing = 0").fetchall()
            held, _, unknown = curate.people_subjects(con, picked)
            if held or unknown:
                raise ReviewError(f"{len(held)} picked photo(s) have a person as the subject and {len(unknown)} "
                                  "aren't analysed; unpick or analyse them first")
            todo = [r for r in picked if render.needs_build(r, self.cfg, self.cfg.out_dir)]
            self._set(step="rendering", done=0, total=len(todo))
            done = [0]

            def tick(r, e):
                done[0] += 1
                self._set(done=done[0])

            stats = render.build_rows(con, self.cfg, todo, jobs=self.jobs or self.cfg["render"]["jobs"], on_done=tick)
            if stats["errors"]:
                path, e = stats["errors"][0]
                raise ReviewError(f"{len(stats['errors'])} photo(s) failed to render, e.g. {Path(path).name}: {e}")
            self._set(step="comparing with the bucket", done=0, total=0)
            prep = push.prepare(con, self.cfg, self.client_factory(), prune=True)
        finally:
            con.close()
        self._prep, self._token = prep, secrets.token_hex(8)
        self._set(phase="ready", summary=prep.summary(), token=self._token, rendered=stats["built"])

    def _run(self) -> None:
        from . import push

        prep = self._prep
        self._prep, self._token = None, None
        total = len(prep.todo) + len(prep.old)
        self._set(step="uploading", done=0, total=total)
        done = [0]

        def tick(n=1):
            done[0] += n
            self._set(done=done[0])

        con = db.connect(self.cfg.db_path)
        try:
            res = push.execute(con, self.cfg, self.client_factory(), prep, jobs=None,
                               on_upload=lambda o: tick(), on_delete=lambda n: tick(n))
        finally:
            con.close()
        self._set(phase="done", result={**res, "photos": len(prep.photos)}, step=None)
