"""Review rounds: presets, saved rounds, reasons and flags, marks, and publishing from the screen to a fake bucket."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from darkroom import aesthetic, config, curate, db, preview, review

STAMP = "2026-01-01T00:00:00+00:00"
# id: (category, people, people_role, faces visible, species, scenes)
PHOTOS = {
    1: ("animals", 0, "none", None, [{"name": "harbor seal", "group": "mammal"}], [{"name": "beach"}]),
    2: ("scene", 0, "none", None, [], [{"name": "sunset"}, {"name": "lake"}]),
    3: ("scene", 1, "subject", None, [], [{"name": "lake"}]),
    4: ("scene", 2, "background", 1, [], [{"name": "city street"}]),
}


@pytest.fixture
def setup(tmp_path):
    import pyvips

    cfg = config.Config(json.loads(json.dumps(config.DEFAULTS)), None)
    cfg["paths"]["state"] = str(tmp_path / "state")
    con = db.connect(cfg.db_path)
    for pid, (cat, people, role, faces, species, scenes) in PHOTOS.items():
        rel = f"a/IMG_{pid:04d}.jpg"
        (tmp_path / "a").mkdir(exist_ok=True)
        y, x = np.mgrid[0:200, 0:300]
        pyvips.Image.new_from_array((x / 300 * 200 + pid).astype(np.uint8)).write_to_file(str(tmp_path / rel))
        con.execute(
            "INSERT INTO photos (id, root, path, size, mtime, width, height, taken, folder, album, album_title, "
            "first_seen, last_seen) VALUES (?, ?, ?, 1, 1, 300, 200, ?, 'a', 'a', 'A', ?, ?)",
            (pid, str(tmp_path), rel, f"2025-06-0{pid}T10:00:00", STAMP, STAMP))
        con.execute(
            "INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, "
            "people_role, largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at) "
            "VALUES (?, '4', 1, 1, ?, ?, 0, ?, 0, ?, ?, ?, ?, 1, '[]', ?)",
            (pid, cat, people, role, 1 if species else 0, "subject" if species else "none", json.dumps(species),
             json.dumps(scenes), STAMP))
        if faces is not None:
            con.execute("INSERT INTO faces VALUES (?, ?, 1, ?, '[]', ?)", (pid, _face_version(), faces, STAMP))
        v = np.zeros(768, dtype=np.float16)
        v[pid] = 1
        con.execute("INSERT INTO embeddings VALUES (?, ?, 768, ?)", (pid, aesthetic.MODEL, v.tobytes()))
    con.commit()
    return cfg, con


def _face_version():
    from darkroom.analyze_version import FACE_VERSION

    return FACE_VERSION


def test_presets_and_names(setup):
    cfg, _ = setup
    assert {"best", "animals", "landscapes", "no-people"} <= set(review.presets(cfg))
    cfg["review"]["presets"] = {"seals": {"species": "seal", "people": "hidden"}}
    assert review.presets(cfg)["seals"] == {"species": "seal", "people": "hidden"}
    cfg["review"]["presets"] = {"bad": {"colour": "red"}}
    with pytest.raises(review.ReviewError):
        review.presets(cfg)
    assert review.slug("Animals, round 2!") == "animals-round-2"
    with pytest.raises(review.ReviewError):
        review.slug("!!!")


def test_scene_filter_matches_any_of(setup):
    _, con = setup
    ids = {r["id"] for r in curate.select(con, scene="sunset|beach")}
    assert ids == {1, 2}


def test_cap_keeps_the_best_scoring(setup):
    _, con = setup
    rows = con.execute("SELECT * FROM photos ORDER BY id").fetchall()
    sc = aesthetic.scores(con)
    kept, over = review.cap(con, rows, 2)
    assert over == 2 and len(kept) == 2
    assert min(sc[r["id"]] for r in kept) >= max(sc[r["id"]] for r in rows if r not in kept)
    assert review.cap(con, rows, 10) == (rows, 0)


def test_rounds_keep_their_photos(setup):
    _, con = setup
    review.save_round(con, "r1", "animals", {"category": "animals"}, [1])
    review.save_round(con, "r1", "animals", {"category": "animals"}, [2])  # adds, never drops
    rnd, rows = review.get_round(con, "r1")
    assert rnd["preset"] == "animals" and [r["id"] for r in rows] == [1, 2]
    curate.set_status(con, [rows[0]], "picked")
    (summary,) = review.list_rounds(con)
    assert (summary["n"], summary["kept"], summary["open"]) == (2, 1, 1)
    with pytest.raises(review.ReviewError):
        review.get_round(con, "nope")


def test_explain_gives_reasons_and_flags(setup):
    cfg, con = setup
    rows = con.execute("SELECT * FROM photos ORDER BY id").fetchall()
    ex = review.explain(con, cfg, rows)
    assert any("harbor seal" in w for w in ex[1]["why"]) and not ex[1]["flags"]
    assert any("sunset" in w for w in ex[2]["why"]) and "no people" in ex[2]["why"]
    assert ex[3]["flags"] == ["a person is the subject"]
    assert "visible face" in ex[4]["flags"][0]


class FakeS3:
    """Just enough of the S3 client for push: listing, uploads, deletes. Records the order of writes."""

    def __init__(self, existing=None):
        self.objects = dict(existing or {})
        self.writes: list[str] = []
        self.bodies: dict[str, bytes] = {}
        self.lock = threading.Lock()

    def get_object(self, Bucket, Key):
        import io

        if Key not in self.bodies:
            e = Exception("not found")
            e.response = {"Error": {"Code": "NoSuchKey"}}
            raise e
        return {"Body": io.BytesIO(self.bodies[Key]), "ETag": '"1"'}

    def get_paginator(self, _):
        objs = self.objects

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "Size": v} for k, v in objs.items() if k.startswith(Prefix)]}
        return P()

    def put_object(self, Bucket, Key, Body, **kw):
        with self.lock:
            self.objects[Key] = len(Body)
            self.writes.append(Key)

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        import os

        with self.lock:
            self.objects[key] = os.path.getsize(path)
            self.writes.append(key)

    def delete_objects(self, Bucket, Delete):
        with self.lock:
            for o in Delete["Objects"]:
                self.objects.pop(o["Key"], None)
                self.writes.append("-" + o["Key"])
        return {}


def _call(base, path, body=None):
    h = {"Content-Type": "application/json", "X-Darkroom": "1"}
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=h if body is not None else {}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _wait(base, phases=("ready", "done", "error")):
    for _ in range(300):
        code, st = _call(base, "/api/publish")
        if st.get("phase") in phases:
            return st
        time.sleep(0.05)
    raise AssertionError(f"publisher stuck: {st}")


def test_screen_marks_and_publishes(setup, tmp_path):
    cfg, con = setup
    rows = con.execute("SELECT * FROM photos WHERE id IN (1, 2)").fetchall()
    review.save_round(con, "r1", None, {}, [1, 2])
    out = tmp_path / "screen"
    preview.build(con, cfg, rows, out, extra=review.explain(con, cfg, rows), meta={"round": "r1", "publish": True})
    data = json.loads((out / "preview.json").read_text())
    assert data["meta"]["round"] == "r1" and all("why" in p for p in data["photos"])

    con.execute("UPDATE photos SET public_id = 'old' WHERE id = 3")
    con.commit()
    s3 = FakeS3({"p/old/x/w300.avif": 10,      # online, but no longer picked: deleted
                 "p/phone1/x/w300.avif": 10})  # put there by another tool: kept
    pub = review.Publisher(cfg, client_factory=lambda: s3, jobs=1)
    server = preview.make_server(cfg, out, "127.0.0.1", 0, round_name="r1", publisher=pub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _call(base, "/api/mark", {"id": 1, "status": "picked"})[0] == 200
        assert _call(base, "/api/mark", {"id": 2, "status": "rejected"})[0] == 200
        marks = con.execute("SELECT round, photo_id, status FROM marks ORDER BY rowid").fetchall()
        assert [tuple(m) for m in marks] == [("r1", 1, "picked"), ("r1", 2, "rejected")]

        # publishing needs prepare first, the token it returned, and an explicit confirm
        assert _call(base, "/api/publish", {"step": "run", "confirm": True, "token": "x"})[0] == 409
        assert _call(base, "/api/publish", {"step": "prepare"})[0] == 202
        st = _wait(base)
        assert st["phase"] == "ready", st
        assert st["summary"]["photos"] == 1 and st["summary"]["upload_images"] > 0 and st["summary"]["delete"] == 1
        assert st["summary"]["upload"] == st["summary"]["upload_images"] + 2  # plus the two manifest files
        assert s3.writes == []  # nothing remote changed yet
        assert _call(base, "/api/publish", {"step": "run", "token": st["token"]})[0] == 400  # no confirm
        assert _call(base, "/api/publish", {"step": "run", "confirm": True, "token": "wrong"})[0] == 409
        assert _call(base, "/api/publish", {"step": "run", "confirm": True, "token": st["token"]})[0] == 202
        done = _wait(base, ("done", "error"))
        assert done["phase"] == "done", done
        uploads = [w for w in s3.writes if not w.startswith("-")]
        assert uploads[-2:] == ["manifest/photos.json", "manifest/albums.json"]  # manifest after every image
        assert s3.writes[-1] == "-p/old/x/w300.avif" and "p/old/x/w300.avif" not in s3.objects
        assert "p/phone1/x/w300.avif" in s3.objects
        assert con.execute("SELECT pushed_at FROM photos WHERE id = 1").fetchone()[0] is not None
        # the token is single-use
        assert _call(base, "/api/publish", {"step": "run", "confirm": True, "token": st["token"]})[0] == 409
    finally:
        server.shutdown()
        server.server_close()


def test_publish_refuses_people_and_stays_off_by_default(setup, tmp_path):
    cfg, con = setup
    curate.set_status(con, con.execute("SELECT * FROM photos WHERE id = 3").fetchall(), "picked")  # forced past the guard
    pub = review.Publisher(cfg, client_factory=lambda: FakeS3(), jobs=1)
    pub.start("prepare")
    for _ in range(200):
        if pub.state["phase"] in ("ready", "error"):
            break
        time.sleep(0.05)
    assert pub.state["phase"] == "error" and "person as the subject" in pub.state["error"]

    rows = con.execute("SELECT * FROM photos WHERE id = 1").fetchall()
    out = tmp_path / "screen"
    preview.build(con, cfg, rows, out)
    server = preview.make_server(cfg, out, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert _call(base, "/api/publish")[0] == 404
        assert _call(base, "/api/publish", {"step": "prepare"})[0] == 404
    finally:
        server.shutdown()
        server.server_close()


def test_cli_review_creates_and_reopens_a_round(setup, tmp_path):
    from typer.testing import CliRunner

    from darkroom import cli

    cfg, con = setup
    toml = tmp_path / "darkroom.toml"
    toml.write_text(f'[paths]\nstate = "{tmp_path / "state"}"\n')
    run = CliRunner()
    cli.state._con = None
    res = run.invoke(cli.app, ["-c", str(toml), "review", "--scene", "sunset|lake", "--category", "scene",
                               "--round", "Sunsets", "--no-serve", "--no-analyze"])
    assert res.exit_code == 0, res.output
    _, rows = review.get_round(con, "sunsets")
    assert [r["id"] for r in rows] == [2]  # not the seal, not the person, not the street
    assert (review.review_dir(cfg) / "sunsets" / "preview.json").is_file()
    cli.state._con = None
    res = run.invoke(cli.app, ["-c", str(toml), "review", "--round", "sunsets", "--no-serve"])
    assert res.exit_code == 0 and "re-opening" in res.output
    cli.state._con = None
    res = run.invoke(cli.app, ["-c", str(toml), "review", "--list"])
    assert "sunsets" in res.output
    cli.state._con = None
