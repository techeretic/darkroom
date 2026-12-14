"""Private preview gallery: render candidates exactly as they would be published, browse them locally,
and mark keep / skip from the viewer. Nothing here uploads anything or touches the publish render cache."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import aesthetic, curate, db, render

STATUSES = ("picked", "rejected", "new")
_DATA = "preview.json"


def preview_dir(cfg) -> Path:
    return cfg.state_dir / "preview"


def _entry(row: sqlite3.Row, a: sqlite3.Row | None, b: dict, score: float | None) -> dict:
    species = json.loads(a["species"]) if a is not None and a["species"] else []
    return {
        "id": row["id"],
        "status": row["status"],
        "name": Path(row["path"]).name,
        "album": row["album"],
        "album_title": row["album_title"],
        "title": row["title"] or row["src_title"] or "",
        "taken": row["taken"][:10] if row["taken"] else None,
        "score": round(score, 2) if score is not None else None,
        "category": a["category"] if a is not None else None,
        "species": sorted({s["name"] for s in species if isinstance(s, dict) and s.get("name")}),
        "width": b["width"],
        "height": b["height"],
        "base": f"p/{row['id']}/{b['hash']}",
        "widths": b["widths"],
        "formats": b["formats"],
        "wallpapers": b["wallpapers"],
        "original": b["original"],
        "lqip": b["lqip"],
        "color": b["color"],
    }


def _reuse_publish_render(cfg, r, out: Path) -> None:
    """Hard-link a photo's existing publish render into the gallery, so already published photos
    are not rendered twice. build_photo then finds it by its hash."""
    if not r["build"] or not r["public_id"]:
        return
    h = json.loads(r["build"]).get("hash")
    src, dst = cfg.out_dir / "p" / r["public_id"] / str(h), out / "p" / str(r["id"]) / str(h)
    if h and (src / "build.json").is_file() and not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(src, dst, copy_function=os.link)
        except OSError:  # another filesystem: copy instead
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)


def build(con: sqlite3.Connection, cfg, rows: list[sqlite3.Row], out: Path, jobs: int = 3, on_done=None,
          groups=None, extra: dict[int, dict] | None = None, meta: dict | None = None) -> dict:
    """Render `rows` into `out` with the publish pipeline and write the gallery. Returns counts and errors.

    With `groups` (similar.Group list), the gallery opens on a side-by-side review of each group.
    `extra` adds fields per photo id (review reasons and flags); `meta` describes the round for the screen."""
    out.mkdir(parents=True, exist_ok=True)
    scores = aesthetic.scores(con)
    found = curate.analysis_by_photo(con)
    keep = {str(r["id"]) for r in rows}
    if (out / "p").is_dir():  # drop photos no longer in the selection
        for d in (out / "p").iterdir():
            if d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)

    def work(r):
        _reuse_publish_render(cfg, r, out)
        focus = (r["focus_x"], r["focus_y"]) if r["focus_x"] is not None else None
        try:
            return r, render.build_photo(Path(r["root"]) / r["path"], out, str(r["id"]), cfg, focus), None
        except Exception as e:  # one bad file must not stop the batch
            return r, None, e

    entries, errors = [], []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for fut in as_completed([pool.submit(work, r) for r in rows]):
            r, b, e = fut.result()
            if e is not None:
                errors.append((r["path"], str(e)))
            else:
                entries.append({**_entry(r, found.get(r["id"]), b, scores.get(r["id"])),
                                **((extra or {}).get(r["id"]) or {})})
            if on_done:
                on_done()
    entries.sort(key=lambda p: (-(p["score"] or 0), p["id"]))
    data = {"photos": entries}
    if meta:
        data["meta"] = meta
    if groups:
        have = {e["id"] for e in entries}
        data["groups"] = [{"id": g.id, "album": g.album, "members": [m for m in g.members if m in have],
                           "suggest": g.keeper} for g in groups]
        data["groups"] = [g for g in data["groups"] if len(g["members"]) > 1]
    (out / _DATA).write_text(json.dumps(data, separators=(",", ":")))
    shutil.copyfile(resources.files("darkroom").joinpath("data/preview.html"), out / "index.html")
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    return {"photos": len(entries), "errors": errors, "bytes": size}


class _Handler(SimpleHTTPRequestHandler):
    """Static files from the gallery folder, plus two small JSON endpoints for keep / skip."""

    db_path: Path
    ids: frozenset[int]
    round: str | None = None
    publisher = None  # review.Publisher when publishing from the screen is allowed
    lock = threading.Lock()

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _json(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        if not self.path.startswith("/p/"):
            self.send_header("Cache-Control", "no-store")
        else:
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        super().end_headers()

    def do_GET(self):
        if self.path == "/api/status":
            con = db.connect(self.db_path)
            try:
                rows = con.execute("SELECT id, status FROM photos").fetchall()
            finally:
                con.close()
            return self._json(200, {str(r["id"]): r["status"] for r in rows if r["id"] in self.ids})
        if self.path == "/api/publish":
            if self.publisher is None:
                return self._json(404, {"error": "publishing is off; start with --allow-publish"})
            return self._json(200, self.publisher.state)
        return super().do_GET()

    def _body(self) -> dict | None:
        # A custom header forces a CORS preflight, which this server never answers: other sites can't post here.
        if self.headers.get("X-Darkroom") != "1" or self.headers.get("Content-Type") != "application/json":
            self._json(403, {"error": "forbidden"})
            return None
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(n, 1024)))
            if not isinstance(body, dict):
                raise TypeError
            return body
        except (ValueError, TypeError):
            self._json(400, {"error": "bad request"})
            return None

    def _publish(self):
        if self.publisher is None:
            return self._json(404, {"error": "publishing is off; start with --allow-publish"})
        body = self._body()
        if body is None:
            return
        from .review import ReviewError

        step = body.get("step")
        if step not in ("prepare", "run"):
            return self._json(400, {"error": "step must be prepare or run"})
        if step == "run" and body.get("confirm") is not True:
            return self._json(400, {"error": "publishing needs confirm: true"})
        try:
            return self._json(202, self.publisher.start(step, body.get("token")))
        except ReviewError as e:
            return self._json(409, {"error": str(e)})

    def do_POST(self):
        if self.path == "/api/publish":
            return self._publish()
        if self.path != "/api/mark":
            return self._json(404, {"error": "not found"})
        body = self._body()
        if body is None:
            return
        try:
            pid, status = int(body["id"]), body["status"]
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"error": "bad request"})
        if self.publisher is not None and self.publisher.busy():
            return self._json(409, {"error": "publishing is running; wait for it to finish"})
        if pid not in self.ids or status not in STATUSES:
            return self._json(400, {"error": "unknown photo or status"})
        with self.lock:
            con = db.connect(self.db_path)
            try:
                row = con.execute("SELECT * FROM photos WHERE id = ?", (pid,)).fetchone()
                if status == "picked":
                    held, _, _ = curate.people_subjects(con, [row])
                    if held:
                        return self._json(409, {"error": "a person is the subject; pick it with --allow-people"})
                curate.set_status(con, [row], status)
                if self.round:
                    from .review import log_mark

                    log_mark(con, self.round, pid, status)
            finally:
                con.close()
        return self._json(200, {"id": pid, "status": status})


def make_server(cfg, out: Path, host: str, port: int, round_name: str | None = None,
                publisher=None) -> ThreadingHTTPServer:
    data = out / _DATA
    if not data.is_file():
        raise FileNotFoundError(f"no gallery in {out}; run `darkroom preview` with filters first")
    ids = frozenset(p["id"] for p in json.loads(data.read_text())["photos"])
    handler = type("Handler", (_Handler,), {"db_path": cfg.db_path, "ids": ids, "round": round_name,
                                            "publisher": publisher})
    return ThreadingHTTPServer((host, port), partial(handler, directory=str(out)))
