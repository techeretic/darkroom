"""End-to-end tests on synthetic photos. Need libvips and exiftool on PATH."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

pyvips = pytest.importorskip("pyvips")

from darkroom import config, curate, db, lightroom, manifest, push, render, scan  # noqa: E402
from darkroom.util import humanize_folder, shutter  # noqa: E402


def make_jpeg(path: Path, w: int, h: int, exif: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    x = pyvips.Image.xyz(w, h)
    im = (x[0] / w * 255).bandjoin([x[1] / h * 255, (x[0] + x[1]) / (w + h) * 255]).cast("uchar")
    im = im.copy(interpretation="srgb")
    im.jpegsave(str(path), Q=85)
    if exif:
        subprocess.run(["exiftool", "-q", "-overwrite_original", *exif, str(path)], check=True)


BASE_EXIF = ["-Make=SONY", "-Model=ILCE-9M3", "-LensModel=FE 24-70mm F2.8 GM II", "-FNumber=8",
             "-ExposureTime=1/250", "-ISO=100", "-FocalLength=35"]
GPS = ["-GPSLatitude=47.6205", "-GPSLatitudeRef=N", "-GPSLongitude=122.3493", "-GPSLongitudeRef=W",
       "-SerialNumber=1234567", "-XMP-crs:Exposure2012=+0.5"]


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "Edited"
    make_jpeg(root / "2025/JUL_01_Alaska/A9300001.jpg", 4200, 2800,
              [*BASE_EXIF, *GPS, "-DateTimeOriginal=2025:07:01 10:00:00", "-XMP-crs:RawFileName=A9300001.ARW"])
    make_jpeg(root / "2025/JUL_02_Alaska/A9300002-Enhanced-NR.jpg", 2800, 4200,
              [*BASE_EXIF, "-DateTimeOriginal=2025:07:02 11:00:00"])
    make_jpeg(root / "2024/FEB_06_MacroAtHome/DSC1.jpg", 1600, 1000,
              [*BASE_EXIF, "-DateTimeOriginal=2024:02:06 09:00:00"])
    make_jpeg(root / "_gsdata_/junk.jpg", 100, 100, [])
    cfg_file = tmp_path / "darkroom.toml"
    cfg_file.write_text(f"""
[sources]
roots = ["{root}"]
[render]
widths = [480, 1600, 3840]
wallpapers = {{ desktop = "3840x2160", phone = "1290x2796" }}
jobs = 2
[privacy]
artist = "Test Person"
copyright = "© Test Person"
[paths]
state = "{tmp_path / 'state'}"
[site]
manifest_dir = "{tmp_path / 'manifest'}"
""")
    cfg = config.load(cfg_file)
    con = db.connect(cfg.db_path)
    return cfg, con, root


def test_humanize():
    assert humanize_folder("JUL_01_Alaska") == "Alaska"
    assert humanize_folder("Aug_13th_First_Day_Of_School") == "First Day Of School"
    assert humanize_folder("JAN_18th_RedwoodsBeachSF") == "Redwoods Beach SF"
    assert humanize_folder("Misty-Mountain-Trail") == "Misty Mountain Trail"
    assert humanize_folder("Basketball_Game_1") == "Basketball Game 1"
    assert humanize_folder("Decorations_1_Party") == "Decorations 1 Party"
    assert shutter(0.004) == "1/250" and shutter(2.0) == "2s"


def test_scan_and_albums(env):
    cfg, con, root = env
    stats = scan.scan(con, cfg)
    assert stats["files"] == 3 and stats["new"] == 3 and stats["gps"] == 1
    rows = {r["path"]: r for r in con.execute("SELECT * FROM photos")}
    a = rows["2025/JUL_01_Alaska/A9300001.jpg"]
    assert (a["album"], a["album_title"], a["width"], a["raw_name"]) == ("2025-alaska", "Alaska", 4200, "A9300001.ARW")
    assert rows["2025/JUL_02_Alaska/A9300002-Enhanced-NR.jpg"]["album"] == "2025-alaska"
    assert rows["2024/FEB_06_MacroAtHome/DSC1.jpg"]["album_title"] == "Macro At Home"
    assert scan.album_for("2024/2024-Diwali/x.jpg", None, {})[2:] == ("2024-diwali", "Diwali")
    assert scan.album_for("2026/Nov_8th_Diwali_2026/x.jpg", None, {})[2:] == ("2026-diwali", "Diwali")
    assert scan.album_for("2025/JUL_01_Alaska/x.jpg", None, {"2025/*Alaska": "Alaska by sea"})[3] == "Alaska by sea"
    stray = {"2025/JUL_01_Alaska/DSC9*.jpg": "Seattle", "2025/*Alaska": "Alaska by sea"}  # first match wins
    assert scan.album_for("2025/JUL_01_Alaska/DSC901.jpg", None, stray)[2:] == ("2025-seattle", "Seattle")
    assert scan.album_for("2025/JUL_01_Alaska/A93.jpg", None, stray)[3] == "Alaska by sea"
    again = scan.scan(con, cfg)
    assert again["unchanged"] == 3 and again["new"] == 0


def test_lightroom_import(env, tmp_path):
    cfg, con, root = env
    scan.scan(con, cfg)
    cat = tmp_path / "cat.lrcat"
    lc = sqlite3.connect(cat)
    lc.executescript("""
    CREATE TABLE Adobe_images (id_local INTEGER PRIMARY KEY, captureTime TEXT, pick REAL, rating REAL, rootFile INTEGER);
    CREATE TABLE AgLibraryFile (id_local INTEGER PRIMARY KEY, baseName TEXT);
    CREATE TABLE AgLibraryKeyword (id_local INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE AgLibraryKeywordImage (id_local INTEGER PRIMARY KEY, image INTEGER, tag INTEGER);
    CREATE TABLE AgLibraryCollection (id_local INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE AgLibraryCollectionImage (id_local INTEGER PRIMARY KEY, collection INTEGER, image INTEGER);
    INSERT INTO AgLibraryFile VALUES (1, 'A9300001'), (2, 'A9300002');
    INSERT INTO Adobe_images VALUES (1, '2025-07-01T10:00:00.120', 1, 5, 1), (2, '2025-07-02T11:00:00', 0, 3, 2);
    INSERT INTO AgLibraryKeyword VALUES (1, 'glacier');
    INSERT INTO AgLibraryKeywordImage VALUES (1, 1, 1);
    INSERT INTO AgLibraryCollection VALUES (1, 'Showcase');
    INSERT INTO AgLibraryCollectionImage VALUES (1, 1, 1);
    """)
    lc.commit()
    lc.close()
    stats = lightroom.import_catalogs(con, [cat])
    assert stats["matched"] == 2 and stats["picks"] == 1
    sel = curate.select(con, lr_collection="showcase")
    assert [r["path"] for r in sel] == ["2025/JUL_01_Alaska/A9300001.jpg"]
    assert lightroom.import_catalogs(con, [cat])["skipped"] == 1


def test_build_manifest_push(env):
    cfg, con, root = env
    scan.scan(con, cfg)
    with pytest.raises(curate.SelectError):
        curate.select(con)
    rows = curate.select(con, album="2025-*")
    assert curate.set_status(con, rows, "picked") == 2
    pid = con.execute("SELECT public_id FROM photos WHERE path LIKE '%A9300001%'").fetchone()[0]
    assert len(pid) == 6

    picked = curate.select(con, status="picked", require_filter=False)
    stats = render.build_rows(con, cfg, picked, jobs=2)
    assert stats["built"] == 2 and not stats["errors"]

    row = con.execute("SELECT * FROM photos WHERE public_id = ?", (pid,)).fetchone()
    b = json.loads(row["build"])
    folder = cfg.out_dir / "p" / pid / b["hash"]
    names = {f.name for f in folder.iterdir()}
    # 4200x2800: every web size; both wallpapers fit (2800 >= 2796) at exact sizes.
    assert {"w480.avif", "w1600.webp", "w3840.avif", "og.jpg", "original.jpg",
            "wall-3840x2160.jpg", "wall-1290x2796.jpg"} <= names
    phone = pyvips.Image.new_from_file(str(folder / "wall-1290x2796.jpg"))
    assert (phone.width, phone.height) == (1290, 2796)
    assert pyvips.Image.new_from_file(str(folder / "wall-3840x2160.jpg")).width == 3840
    # Portrait 2800x4200: too narrow for a 3840 desktop wallpaper (never upscaled), web sizes capped at 2800.
    port = json.loads(con.execute("SELECT build FROM photos WHERE path LIKE '%A9300002%'").fetchone()[0])
    assert port["wallpapers"] == {"phone": "wall-1290x2796.jpg"} and port["widths"] == [480, 1600, 2800]
    assert pyvips.Image.new_from_file(str(folder / "og.jpg")).height == 630

    # Privacy: GPS, serial and Lightroom settings gone everywhere; camera + credit kept on the original.
    assert render.privacy_leaks(cfg.out_dir) == []
    meta = json.loads(subprocess.run(["exiftool", "-json", "-Make", "-Model", "-Artist", "-GPSLatitude",
                                      str(folder / "original.jpg")], capture_output=True, text=True).stdout)[0]
    assert meta["Make"] == "SONY" and meta["Artist"] == "Test Person" and "GPSLatitude" not in meta
    web = json.loads(subprocess.run(["exiftool", "-json", "-Make", str(folder / "w480.webp")],
                                    capture_output=True, text=True).stdout)[0]
    assert "Make" not in web

    # Up to date → nothing to do; a focal point → new hash folder, old one removed.
    picked = curate.select(con, status="picked", require_filter=False)
    assert render.build_rows(con, cfg, picked)["todo"] == 0
    curate.annotate(con, row, title="Glacier light", focus=(0.2, 0.5))
    picked = curate.select(con, status="picked", require_filter=False)
    assert render.build_rows(con, cfg, picked)["built"] == 1
    b2 = json.loads(con.execute("SELECT build FROM photos WHERE public_id = ?", (pid,)).fetchone()[0])
    assert b2["hash"] != b["hash"] and not folder.exists()

    photos, albums = manifest.build(con, cfg)
    assert manifest.validate(photos, albums) == []
    p = next(x for x in photos if x["id"] == pid)
    assert p["title"] == "Glacier light" and p["slug"] == "glacier-light"
    assert p["exif"] == {"camera": "Sony α9 III", "lens": "FE 24-70mm F2.8 GM II", "focal": 35,
                         "aperture": 8.0, "shutter": "1/250", "iso": 100}
    assert p["base"] == f"p/{pid}/{b2['hash']}" and p["lqip"].startswith("data:image/webp;base64,")
    assert albums == [{"id": "2025-alaska", "title": "Alaska", "year": "2025", "count": 2, "cover": photos[0]["id"]}]
    pp, ap = manifest.write(photos, albums, cfg.manifest_dir)
    assert len(json.loads(pp.read_text())) == 2

    objs = push.plan(photos, albums, cfg)
    by_key = {o.key: o for o in objs}
    assert by_key[f"{p['base']}/wall-3840x2160.jpg"].headers["ContentDisposition"] == \
        'attachment; filename="glacier-light-3840x2160.jpg"'
    assert by_key[f"{p['base']}/w480.avif"].headers["ContentDisposition"] == "inline"
    assert by_key[f"{p['base']}/w480.avif"].headers["ContentType"] == "image/avif"
    remote = {o.key: o.size for o in objs}
    assert [o.key for o in push.missing(objs, remote)] == ["manifest/photos.json", "manifest/albums.json"]
    # an old render, an unpicked photo and the manifest: only the first two are stale
    remote_old = {**remote, "p/abc123/0000000000/w480.avif": 10, f"{p['base'][:-10]}ffffffffff/original.jpg": 20,
                  "manifest/photos.json": 1}
    assert push.stale(objs, remote_old) == sorted(["p/abc123/0000000000/w480.avif",
                                                   f"{p['base'][:-10]}ffffffffff/original.jpg"])

    class FakeS3:
        def __init__(self):
            self.calls = []

        def delete_objects(self, Bucket, Delete):
            self.calls.append([o["Key"] for o in Delete["Objects"]])
            return {}

    s3 = FakeS3()
    assert push.delete(s3, "b", [f"p/x/{i}" for i in range(2500)]) == 2500
    assert [len(c) for c in s3.calls] == [1000, 1000, 500]


def test_unknown_config_key(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text("[render]\nwidht = [1]\n")
    with pytest.raises(config.ConfigError):
        config.load(f)


def test_upload_sends_manifest_last_and_not_after_a_failure(tmp_path):
    import threading

    files = []
    for i in range(20):
        f = tmp_path / f"w{i}.avif"
        f.write_bytes(b"x" * (i + 1))
        files.append(push.Obj(key=f"p/a/h/w{i}.avif", path=f, size=i + 1))
    objs = files + [push.Obj(key="manifest/photos.json", path=None, size=2, body=b"[]")]

    class FakeS3:
        def __init__(self, fail_on=None):
            self.order, self.lock, self.fail_on = [], threading.Lock(), fail_on

        def upload_file(self, path, bucket, key, ExtraArgs=None):
            if key == self.fail_on:
                raise OSError("network down")
            with self.lock:
                self.order.append(key)

        def put_object(self, Bucket, Key, Body, **headers):
            with self.lock:
                self.order.append(Key)

    s3 = FakeS3()
    assert push.upload(s3, "b", objs, jobs=6) == sum(o.size for o in objs)
    assert len(s3.order) == 21 and s3.order[-1] == "manifest/photos.json"

    s3 = FakeS3(fail_on="p/a/h/w7.avif")
    with pytest.raises(OSError):
        push.upload(s3, "b", objs, jobs=6)
    assert "manifest/photos.json" not in s3.order


def test_refresh_headers_only_touches_changed_downloads(tmp_path):
    f = tmp_path / "x.jpg"
    f.write_bytes(b"x")
    att = lambda name: {"ContentType": "image/jpeg", "ContentDisposition": f'attachment; filename="{name}"'}
    objs = [
        push.Obj(key="p/a/h/original.jpg", path=f, size=1, headers=att("new-title-original.jpg")),
        push.Obj(key="p/a/h/wall-3840x2160.jpg", path=f, size=1, headers=att("new-title-3840x2160.jpg")),
        push.Obj(key="p/a/h/w480.avif", path=f, size=1, headers={"ContentDisposition": "inline"}),
        push.Obj(key="p/b/h/original.jpg", path=f, size=1, headers=att("b-original.jpg")),  # not uploaded yet
    ]
    remote = {"p/a/h/original.jpg": 1, "p/a/h/wall-3840x2160.jpg": 1, "p/a/h/w480.avif": 1}

    class FakeS3:
        def __init__(self):
            self.copied = []
            self.meta = {"p/a/h/original.jpg": 'attachment; filename="old-title-original.jpg"',
                         "p/a/h/wall-3840x2160.jpg": 'attachment; filename="new-title-3840x2160.jpg"'}

        def head_object(self, Bucket, Key):
            return {"ContentDisposition": self.meta[Key]}

        def copy_object(self, Bucket, Key, CopySource, MetadataDirective, **headers):
            assert CopySource == {"Bucket": Bucket, "Key": Key} and MetadataDirective == "REPLACE"
            self.copied.append((Key, headers["ContentDisposition"]))

    s3 = FakeS3()
    assert push.refresh_headers(s3, "b", objs, remote, jobs=4) == 1
    assert s3.copied == [("p/a/h/original.jpg", 'attachment; filename="new-title-original.jpg"')]

