"""Analysis logic that doesn't need a GPU: focus measure, box handling, roles, filters."""

from __future__ import annotations

import json

import pytest

np = pytest.importorskip("numpy")

from darkroom import analyze as an  # noqa: E402
from darkroom import curate, db  # noqa: E402

CFG = {"focus_ratio": 0.3, "person_subject_area": 0.02, "person_subject_height": 0.25, "animal_subject_area": 0.002,
       "person_dominant_area": 0.10, "person_dominant_height": 0.5}


def frame_with_sharp_patch(h=640, w=960, patch=(320, 480, 640, 960)):
    """Smooth gradient everywhere, a high-frequency checkerboard in one region (the focus plane)."""
    y, x = np.mgrid[0:h, 0:w]
    img = (x / w * 120 + y / h * 60).astype(np.float32)
    y0, x0, y1, x1 = patch
    img[y0:y1, x0:x1] += ((x[y0:y1, x0:x1] // 2 + y[y0:y1, x0:x1] // 2) % 2) * 80
    return img.clip(0, 255).astype(np.uint8)


def det(kind, box, score=0.9, label=None):
    return {"kind": kind, "label": label or kind, "score": score, "box": box}


def test_focus_separates_sharp_and_soft_regions():
    gray = frame_with_sharp_patch()
    tiles = an.tile_sharpness(gray)
    sharp_box = [0.55, 0.55, 0.95, 0.95]  # inside the checkerboard (bottom right)
    soft_box = [0.05, 0.05, 0.40, 0.40]
    ref = an.frame_reference(tiles)
    assert an.region_sharpness(tiles, sharp_box, 960, 640) / ref > 0.8
    assert an.region_sharpness(tiles, soft_box, 960, 640) / ref < 0.05


def test_roles_and_category():
    gray = frame_with_sharp_patch()
    tiles = an.tile_sharpness(gray)
    dets = [
        det("person", [0.55, 0.55, 0.95, 0.95]),        # sharp and big → subject
        det("person", [0.05, 0.05, 0.25, 0.40]),        # mid-sized but soft → background
        det("person", [0.60, 0.60, 0.62, 0.63]),        # sharp but tiny → background
    ]
    an.assign_roles(dets, tiles, 960, 640, CFG)
    assert [d["role"] for d in dets] == ["subject", "background", "background"]
    s = an.summarize(dets)
    assert (s["category"], s["people"], s["people_in_focus"], s["people_role"]) == ("people", 3, 2, "subject")

    # A person filling much of the frame is the subject even when the focus measure calls them soft
    # (regression: close-up portrait whose jacket texture was sharper than the face).
    soft_close_up = [det("person", [0.0, 0.0, 0.45, 0.45])]
    an.assign_roles(soft_close_up, tiles, 960, 640, CFG)
    assert soft_close_up[0]["in_focus"] is False and soft_close_up[0]["role"] == "subject"
    soft_mid = [det("person", [0.05, 0.05, 0.25, 0.40])]  # 7% of the frame, 35% tall, soft
    an.assign_roles(soft_mid, tiles, 960, 640, CFG)
    assert soft_mid[0]["role"] == "background"

    animals = [dict(det("animal", [0.55, 0.55, 0.70, 0.70], label="bird"), species="osprey", group="bird",
                    species_score=0.8)]
    an.assign_roles(animals, tiles, 960, 640, CFG)
    s = an.summarize(animals)
    assert s["category"] == "animals" and s["people_role"] == "none"
    assert s["species"] == [{"name": "osprey", "group": "bird", "score": 0.8, "count": 1, "in_focus": True}]
    assert an.summarize([])["category"] == "scene"


def test_box_cleanup():
    a = det("animal", [0.1, 0.1, 0.5, 0.5], 0.9)
    dup = det("animal", [0.12, 0.1, 0.5, 0.52], 0.6)
    other = det("animal", [0.6, 0.6, 0.8, 0.8], 0.5)
    assert an.merge_boxes([dup, a, other]) == [a, other]
    container = det("animal", [0.0, 0.0, 0.9, 0.9], 0.95)  # bee + its flower
    assert an.drop_containers([container, other]) == [other]
    person = det("person", [0.1, 0.1, 0.5, 0.5])
    assert an.drop_people_as_animals([a, other], [person]) == [other]


def test_content_filters_and_people_guard(tmp_path):
    con = db.connect(tmp_path / "t.db")
    stamp = db.now()
    for i, (cat, people, role, species, scenes) in enumerate([
        ("people", 2, "subject", [], [{"name": "group of people", "score": 0.5}]),
        ("animals", 0, "none", [{"name": "bald eagle", "group": "bird", "count": 1}], [{"name": "wildlife", "score": 0.4}]),
        ("scene", 9, "background", [], [{"name": "glacier", "score": 0.8}]),
        ("scene", 0, "none", [], [{"name": "sunset", "score": 0.6}]),
    ], start=1):
        con.execute("INSERT INTO photos (id, root, path, size, mtime, folder, album, album_title, first_seen, last_seen) "
                    "VALUES (?, '/r', ?, 1, 1, 'f', 'a', 'A', ?, ?)", (i, f"f/{i}.jpg", stamp, stamp))
        con.execute("INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, "
                    "people_role, largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at) "
                    "VALUES (?, '3', 1, 1, ?, ?, 0, ?, 0, ?, 'none', ?, ?, 1, '[]', ?)",
                    (i, cat, people, role, len(species), json.dumps(species), json.dumps(scenes), stamp))
    con.execute("INSERT INTO photos (id, root, path, size, mtime, folder, album, album_title, first_seen, last_seen) "
                "VALUES (5, '/r', 'f/5.jpg', 1, 1, 'f', 'a', 'A', ?, ?)", (stamp, stamp))
    paths = lambda rows: [r["path"] for r in rows]
    assert paths(curate.select(con, people="none")) == ["f/2.jpg", "f/4.jpg"]
    assert paths(curate.select(con, people="background")) == ["f/3.jpg"]
    assert paths(curate.select(con, species="bird")) == ["f/2.jpg"]
    assert paths(curate.select(con, species="eagle", category="animals")) == ["f/2.jpg"]
    assert paths(curate.select(con, scene="glacier")) == ["f/3.jpg"]
    with pytest.raises(curate.SelectError):
        curate.select(con, category="dogs")
    held, ok, unknown = curate.people_subjects(con, curate.select(con, album="a"))
    assert (paths(held), paths(ok), paths(unknown)) == (["f/1.jpg"], ["f/2.jpg", "f/3.jpg", "f/4.jpg"], ["f/5.jpg"])


def test_stage_classify_and_hidden_filter(tmp_path):
    from darkroom import stage

    con = db.connect(tmp_path / "s.db")
    stamp = db.now()
    cases = [  # people, people_role, animal_role, faces row (visible) or None
        (0, "none", "subject", 0),            # 1 animals
        (0, "none", "none", 0),               # 2 no-people
        (4, "background", "none", 0),         # 3 background people, no visible face
        (4, "background", "none", 2),         # 4 background people, faces visible
        (4, "background", "none", None),      # 5 background people, not face-checked
        (1, "subject", "none", None),         # 6 person is the subject
        (0, "none", "subject", 1),            # 7 no person detected, but a face was found (missed person)
        (0, "none", "none", None),            # 8 no people, not face-checked yet
    ]
    for i, (people, prole, arole, faces) in enumerate(cases, start=1):
        con.execute("INSERT INTO photos (id, root, path, size, mtime, folder, album, album_title, first_seen, last_seen) "
                    "VALUES (?, ?, ?, 10, 1, 'f', 'a', 'A', ?, ?)", (i, str(tmp_path), f"src/{i}.jpg", stamp, stamp))
        con.execute("INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, "
                    "people_role, largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at) "
                    "VALUES (?, '4', 10, 1, 'scene', ?, 0, ?, 0, 0, ?, '[]', '[]', 1, '[]', ?)",
                    (i, people, prole, arole, stamp))
        if faces is not None:
            con.execute("INSERT INTO faces VALUES (?, ?, 1, ?, '[]', ?)", (i, an.FACE_VERSION, faces, stamp))
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / f"{i}.jpg").write_bytes(b"x" * 10)
    items, skipped = stage.plan(con)
    assert {it["row"]["id"]: it["set"] for it in items} == {1: "animals", 2: "no-people", 3: "background-people"}
    assert sum(skipped.values()) == 5
    assert [r["id"] for r in curate.select(con, people="hidden")] == [1, 2, 3]
    dest = tmp_path / "staging"
    assert stage.copy(items, dest)["copied"] == 3
    assert (dest / "animals" / "a" / "1.jpg").read_bytes() == b"x" * 10
    assert stage.copy(items, dest)["skipped"] == 3  # idempotent
    csv_path, readme = stage.write_index(items, skipped, dest)
    assert len(csv_path.read_text().splitlines()) == 4 and "background-people" in readme.read_text()
