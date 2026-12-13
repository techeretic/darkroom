"""Preview gallery: renders with the publish pipeline, never picks on its own, keep / skip over HTTP."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import numpy as np
import pytest

from darkroom import aesthetic, config, db, preview

STAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def setup(tmp_path):
    import pyvips

    cfg = config.Config(json.loads(json.dumps(config.DEFAULTS)), None)
    cfg["paths"]["state"] = str(tmp_path / "state")
    con = db.connect(cfg.db_path)
    for pid, role in ((1, "none"), (2, "subject")):
        rel = f"a/IMG_{pid:04d}.jpg"
        (tmp_path / "a").mkdir(exist_ok=True)
        y, x = np.mgrid[0:200, 0:300]
        pyvips.Image.new_from_array((x / 300 * 200 + pid).astype(np.uint8)).write_to_file(str(tmp_path / rel))
        con.execute(
            "INSERT INTO photos (id, root, path, size, mtime, width, height, taken, folder, album, album_title, "
            "first_seen, last_seen) VALUES (?, ?, ?, 1, 1, 300, 200, '2025-06-01T10:00:00', 'a', 'a', 'A', ?, ?)",
            (pid, str(tmp_path), rel, STAMP, STAMP))
        con.execute(
            "INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, "
            "people_role, largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at) "
            "VALUES (?, '4', 1, 1, 'scene', 0, 0, ?, 0, 0, 'none', '[]', '[]', 1, '[]', ?)", (pid, role, STAMP))
        v = np.zeros(768, dtype=np.float16)
        v[pid] = 1
        con.execute("INSERT INTO embeddings VALUES (?, ?, 768, ?)", (pid, aesthetic.MODEL, v.tobytes()))
    con.commit()
    return cfg, con, tmp_path / "gallery"


def test_build_writes_gallery_without_picking(setup):
    cfg, con, out = setup
    rows = con.execute("SELECT * FROM photos").fetchall()
    stats = preview.build(con, cfg, rows, out, jobs=2)
    assert stats["photos"] == 2 and not stats["errors"]
    data = json.loads((out / "preview.json").read_text())["photos"]
    p = next(p for p in data if p["id"] == 1)
    assert p["widths"] == [300] and (out / p["base"] / "w300.avif").is_file() and (out / p["base"] / "original.jpg").is_file()
    assert (out / "index.html").read_text().startswith("<!DOCTYPE html>")
    # nothing picked, the publish cache untouched
    assert {r[0] for r in con.execute("SELECT status FROM photos")} == {"new"}
    assert con.execute("SELECT count(*) FROM photos WHERE build IS NOT NULL").fetchone()[0] == 0
    assert not cfg.out_dir.exists()
    # a later, smaller selection drops what is no longer in it
    preview.build(con, cfg, rows[:1], out)
    assert sorted(d.name for d in (out / "p").iterdir()) == ["1"]


def _post(base, body, headers=None):
    h = {"Content-Type": "application/json", "X-Darkroom": "1"} if headers is None else headers
    req = urllib.request.Request(base + "/api/mark", data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server_marks_and_guards(setup):
    cfg, con, out = setup
    preview.build(con, cfg, con.execute("SELECT * FROM photos").fetchall(), out)
    server = preview.make_server(cfg, out, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _post(base, {"id": 1, "status": "picked"})[0] == 200
        row = con.execute("SELECT status, public_id FROM photos WHERE id = 1").fetchone()
        assert row["status"] == "picked" and row["public_id"]
        assert _post(base, {"id": 2, "status": "picked"})[0] == 409          # person as subject
        assert _post(base, {"id": 2, "status": "rejected"})[0] == 200
        assert _post(base, {"id": 99, "status": "picked"})[0] == 400         # not in the gallery
        assert _post(base, {"id": 1, "status": "published"})[0] == 400       # unknown status
        assert _post(base, {"id": 1, "status": "new"}, headers={"Content-Type": "text/plain"})[0] == 403
        with urllib.request.urlopen(base + "/api/status") as r:
            assert json.loads(r.read()) == {"1": "picked", "2": "rejected"}
        with urllib.request.urlopen(base + "/../state/darkroom.db") as r:   # no escaping the gallery folder
            assert b"SQLite" not in r.read()
    except urllib.error.HTTPError as e:
        assert e.code == 404
    finally:
        server.shutdown()
        server.server_close()
