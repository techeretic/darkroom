"""Publishing must not remove photos that something other than this database put in the bucket."""

from __future__ import annotations

import io
import json

import pytest

from darkroom import config, db, manifest, push

STAMP = "2026-01-01T00:00:00+00:00"


class Err(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class Bucket:
    """Just enough of S3, with ETags and If-Match."""

    def __init__(self):
        self.data: dict[str, bytes] = {}

    def etag(self, key):
        return f'"{hash(self.data[key])}"'

    def get_object(self, Bucket, Key):
        if Key not in self.data:
            raise Err("NoSuchKey")
        return {"Body": io.BytesIO(self.data[Key]), "ETag": self.etag(Key)}

    def put_object(self, Bucket, Key, Body, IfMatch=None, **kw):
        if IfMatch and IfMatch != self.etag(Key):
            raise Err("PreconditionFailed")
        self.data[Key] = Body

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        with open(path, "rb") as f:
            self.data[key] = f.read()

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            del self.data[o["Key"]]
        return {}

    def get_paginator(self, _):
        class P:
            def paginate(_, Bucket, Prefix):
                yield {"Contents": [{"Key": k, "Size": len(v)} for k, v in self.data.items() if k.startswith(Prefix)]}
        return P()

    def ids(self):
        return [p["id"] for p in json.loads(self.data["manifest/photos.json"])]

    def albums(self):
        return {a["id"]: a for a in json.loads(self.data["manifest/albums.json"])}


def entry(pid, album, taken="2026-12-20"):
    return {"id": pid, "slug": "x", "title": "Phone", "caption": "A gull.", "album": album, "taken": taken, "width": 9,
            "height": 9, "base": f"p/{pid}/h", "widths": [9], "formats": ["webp"], "lqip": "", "color": "#000000", "alt": "x",
            "exif": {}, "wallpapers": {}, "og": None, "original": {"file": "original.jpg", "bytes": 1},
            "license": "CC-BY-4.0", "tags": ["birds"], "a_future_field": 1}


@pytest.fixture
def setup(tmp_path):
    cfg = config.Config(json.loads(json.dumps(config.DEFAULTS)), None)
    cfg["paths"]["state"], cfg["paths"]["out"] = str(tmp_path / "state"), str(tmp_path / "out")
    con = db.connect(cfg.db_path)
    for i, (pid, status) in enumerate([("own111", "picked"), ("own222", "rejected")], 1):
        folder = cfg.out_dir / "p" / pid / "h"
        folder.mkdir(parents=True)
        (folder / "w9.webp").write_bytes(b"img")
        b = {"hash": "h", "width": 9, "height": 9, "widths": [9], "formats": ["webp"], "lqip": "", "color": "#000000",
             "wallpapers": {}, "og": None, "original": {"file": "original.jpg", "bytes": 1}}
        con.execute("INSERT INTO photos (id, root, path, size, mtime, folder, album, album_title, year, taken, status, public_id, "
                    "build, first_seen, last_seen) VALUES (?, '/', ?, 1, 1, 'f', '2026-coast', 'Coast', '2026', "
                    "'2026-12-01T10:00:00', ?, ?, ?, ?, ?)", (i, f"{i}.jpg", status, pid, json.dumps(b), STAMP, STAMP))
    con.commit()
    s3 = Bucket()
    live = [entry("phone1", "2026-phone"), entry("phone2", "2026-coast", "2026-11-01"), entry("own222", "2026-coast")]
    s3.data["manifest/photos.json"] = json.dumps(live).encode()
    s3.data["manifest/albums.json"] = json.dumps([
        {"id": "2026-phone", "title": "Phone", "year": "2026", "count": 1, "cover": "phone1"},
        {"id": "2026-coast", "title": "Coast", "year": "2026", "count": 2, "cover": "own222"}]).encode()
    for pid in ("phone1", "phone2", "own222", "strays"):  # strays: files only, in no manifest
        s3.data[f"p/{pid}/h/w9.webp"] = b"img"
    return cfg, con, s3, live


def test_unknown_photos_stay_and_unpicked_ones_go(setup):
    cfg, con, s3, live = setup
    prep = push.prepare(con, cfg, s3, prune=True)
    assert prep.old == ["p/own222/h/w9.webp"]
    assert (prep.summary()["kept_unknown"], prep.summary()["kept_unknown_files"]) == (2, 3)
    push.execute(con, cfg, s3, prep)
    assert s3.ids() == ["phone1", "own111", "phone2"]  # newest first
    assert next(p for p in json.loads(s3.data["manifest/photos.json"]) if p["id"] == "phone1") == live[0]
    assert s3.albums()["2026-phone"] == {"id": "2026-phone", "title": "Phone", "year": "2026", "count": 1, "cover": "phone1"}
    assert (s3.albums()["2026-coast"]["count"], s3.albums()["2026-coast"]["cover"]) == (2, "own111")
    assert {k for k in s3.data if k.startswith("p/")} == {f"p/{i}/h/w9.webp" for i in ("own111", "phone1", "phone2", "strays")}
    before = dict(s3.data)
    push.execute(con, cfg, s3, push.prepare(con, cfg, s3, prune=True))
    assert s3.data == before  # publishing again changes nothing


@pytest.mark.parametrize("by_flag", [True, False])
def test_opting_out(setup, by_flag):
    cfg, con, s3, _ = setup
    if not by_flag:
        cfg["r2"]["keep_unknown"] = False
    push.execute(con, cfg, s3, push.prepare(con, cfg, s3, prune=True, keep_unknown=False if by_flag else None))
    assert s3.ids() == ["own111"] and set(s3.albums()) == {"2026-coast"}
    assert [k for k in s3.data if k.startswith("p/")] == ["p/own111/h/w9.webp"]


def test_first_publish_to_an_empty_bucket(setup):
    cfg, con, _, _ = setup
    s3 = Bucket()
    push.execute(con, cfg, s3, push.prepare(con, cfg, s3, prune=True))
    assert s3.ids() == ["own111"]


def test_stops_when_the_live_manifest_cannot_be_trusted(setup):
    cfg, con, s3, live = setup
    good = s3.data["manifest/photos.json"]
    for bad in (b"<html>", b'{"a": 1}', b'[{"title": "no id"}]', json.dumps([{**live[0], "widths": []}]).encode()):
        s3.data["manifest/photos.json"] = bad
        with pytest.raises(push.PushError):
            push.prepare(con, cfg, s3)
    s3.data["manifest/photos.json"] = good
    s3.get_object = lambda **_: (_ for _ in ()).throw(Err("AccessDenied"))
    with pytest.raises(push.PushError, match="can't read"):
        push.prepare(con, cfg, s3)


def test_does_not_overwrite_a_manifest_that_changed_meanwhile(setup):
    cfg, con, s3, live = setup
    prep = push.prepare(con, cfg, s3, prune=True)
    s3.data["manifest/photos.json"] = json.dumps([*live, entry("phone3", "2026-phone")]).encode()
    with pytest.raises(push.PushError, match="changed by something else"):
        push.execute(con, cfg, s3, prep)
    assert "phone3" in s3.ids() and "p/own222/h/w9.webp" in s3.data  # nothing overwritten, nothing deleted


def test_album_cover_moves_when_the_old_cover_is_gone():
    live = [entry("phone1", "trip")]
    albums = [{"id": "trip", "title": "Trip", "year": "2026", "count": 5, "cover": "gone11"}]
    _, out, kept = manifest.add_unknown([], [], live, albums, {"gone11"})
    assert out == [{"id": "trip", "title": "Trip", "year": "2026", "count": 1, "cover": "phone1"}] and kept == live
