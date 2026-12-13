"""Culling without a GPU: aesthetic score, burst / near-duplicate / version / copy groups, keepers."""

from __future__ import annotations

import json
import math

import numpy as np
import pytest

from darkroom import aesthetic, config, curate, db, similar

CFG = config.Config(json.loads(json.dumps(config.DEFAULTS)), None)
STAMP = "2026-01-01T00:00:00+00:00"


def unit(k: int, mix: float = 1.0, other: int | None = None) -> np.ndarray:
    """A 768-d unit vector: basis k, rotated towards basis `other` so that cos(angle) = mix."""
    v = np.zeros(768, dtype=np.float32)
    v[k] = mix
    if other is not None:
        v[other] = math.sqrt(1 - mix * mix)
    return v


def picture(path, square_at: int, w: int = 96, h: int = 64):
    """A grey gradient with one bright square: where the square sits is the 'composition'."""
    import pyvips

    y, x = np.mgrid[0:h, 0:w]
    img = (x / w * 80 + 40).astype(np.uint8)
    img[16:48, square_at:square_at + 24] = 230
    path.parent.mkdir(parents=True, exist_ok=True)
    pyvips.Image.new_from_array(img).write_to_file(str(path))


def add(con, tmp_path, pid, album, name, taken, emb, square_at, sharp=100.0, status="new", folder=None):
    folder = folder or album
    rel = f"{folder}/{name}"
    picture(tmp_path / rel, square_at)
    con.execute(
        "INSERT INTO photos (id, root, path, size, mtime, width, height, taken, model, folder, album, album_title, "
        "status, first_seen, last_seen) VALUES (?, ?, ?, 1, 1, 96, 64, ?, 'CAM', ?, ?, ?, ?, ?, ?)",
        (pid, str(tmp_path), rel, taken, folder, album, album, status, STAMP, STAMP))
    con.execute(
        "INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, people_role, "
        "largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at) "
        "VALUES (?, '4', 1, 1, 'scene', 0, 0, 'none', 0, 0, 'none', '[]', '[]', ?, '[]', ?)", (pid, sharp, STAMP))
    con.execute("INSERT INTO embeddings VALUES (?, ?, 768, ?)",
                (pid, aesthetic.MODEL, emb.astype(np.float16).tobytes()))


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "c.db")
    t = lambda s: f"2025-06-01T10:00:{s:02d}"
    # album "a": a burst (1, 2), a look-alike with a different composition (3), two exports of one frame (4, 5)
    add(c, tmp_path, 1, "a", "DSC00001.jpg", t(0), unit(0), 10, sharp=100)
    add(c, tmp_path, 2, "a", "DSC00002.jpg", t(2), unit(0, 0.95, 1), 12, sharp=50)
    add(c, tmp_path, 3, "a", "DSC00003.jpg", t(5), unit(0, 0.97, 2), 66)
    add(c, tmp_path, 4, "a", "DSC00004-HDR.jpg", t(40), unit(3), 40)
    add(c, tmp_path, 5, "a", "DSC00004-Enhanced-NR.jpg", t(40), unit(4), 70)
    # date-named files are not versions of each other
    add(c, tmp_path, 6, "a", "2025-06-01 10.00.50.jpg", t(50), unit(5), 10)
    add(c, tmp_path, 7, "a", "2025-06-01 10.00.55.jpg", t(55), unit(6), 10)
    # the same export saved again in a smaller folder
    add(c, tmp_path, 8, "z-copies", "DSC00001.jpg", t(0), unit(0), 10)
    # album "b": 9~10 and 10~11 are near-dups, 9 and 11 are not: complete linkage keeps 11 out
    add(c, tmp_path, 9, "b", "P1.jpg", "2025-06-02T09:00:00", unit(7), 10)
    add(c, tmp_path, 10, "b", "P2.jpg", "2025-06-02T11:00:00", unit(7, 0.985, 8), 10)
    add(c, tmp_path, 11, "b", "P3.jpg", "2025-06-02T13:00:00", unit(7, 2 * 0.985 ** 2 - 1, 8), 10)  # twice the angle
    c.commit()
    return c


def test_aesthetic_head_is_the_bundled_affine_map(con):
    w, b = aesthetic._head()
    assert w.shape == (768,) and 4 < b < 7
    scores = aesthetic.scores(con)
    assert scores[1] == pytest.approx(float(w[0]) + b, abs=1e-3)
    assert len(scores) == 11


def test_frame_key():
    assert similar.frame_key("x/DSC01234-Enhanced-NR.jpg") == "DSC01234"
    assert similar.frame_key("A1_02754-HDR-2.jpg") == "A1_02754"
    assert similar.frame_key("7RV05556-HDR-topaz-exposure.jpeg") == "7RV05556"
    assert similar.frame_key("2025-06-01 10.00.50.jpg") is None
    assert similar.frame_key("sunset.jpg") is None


def test_groups(con):
    groups = {tuple(sorted(g.members)): g for g in similar.find_groups(con, CFG)}
    burst = groups[(1, 2, 8)]  # burst plus the copy of frame 1 from the other folder
    assert burst.reasons == {"burst", "copy"} and burst.keeper == 1  # 2 is much softer
    assert groups[(4, 5)].reasons == {"versions"}
    assert {(9, 10), (10, 11)} & set(groups) and (9, 10, 11) not in groups
    assert not any(3 in m or 6 in m or 7 in m for m in groups)  # different layout / unrelated


def test_picked_frame_wins_and_best_of_group_filter(con):
    con.execute("UPDATE photos SET status = 'picked' WHERE id = 2")
    keeper = {g.keeper for g in similar.find_groups(con, CFG) if 1 in g.members}
    assert keeper == {2}
    con.execute("UPDATE photos SET status = 'new' WHERE id = 2")
    ids = [r["id"] for r in curate.select(con, album="a", best_of_group=True, cfg=CFG)]
    assert 1 in ids and 2 not in ids and 3 in ids and len({4, 5} & set(ids)) == 1
    copies = [r["id"] for r in curate.select(con, album="z-copies", best_of_group=True, cfg=CFG)]
    assert copies == []  # the copy is never the keeper of its original's group


def test_min_score(con):
    scores = aesthetic.scores(con)
    cut = sorted(scores.values())[5]
    ids = [r["id"] for r in curate.select(con, min_score=cut)]
    assert ids and all(scores[i] >= cut for i in ids)


def test_repeats_need_content_and_composition(con):
    rows = con.execute("SELECT * FROM photos WHERE album IN ('a', 'b')").fetchall()
    groups = {tuple(g.members): g for g in similar.find_repeats(con, CFG, rows)}
    assert (1, 2) in groups and groups[(1, 2)].keeper == 1  # sharper frame suggested
    assert not any(3 in m for m in groups)  # same content, different composition: not a repeat
    assert (9, 10, 11) in groups  # looser than near-dup: all three are within repeat_sim of each other
    assert all(len({r["album"] for r in rows if r["id"] in m}) == 1 for m in groups)
