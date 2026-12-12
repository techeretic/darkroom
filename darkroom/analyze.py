"""Content analysis: who/what is in each photo, and is it in focus.

For every photo (at `size` px on the long side):
  people   RT-DETR (COCO) person boxes
  animals  OWLv2 open-vocabulary boxes ("a bird", "an insect", …) merged with COCO animal boxes
  species  CLIP zero-shot on each animal crop against labels.SPECIES
  scenes   CLIP zero-shot on the whole frame against labels.SCENES
  focus    Laplacian energy per 32 px tile; a box is in focus when its sharpest tiles reach
           `focus_ratio` of the sharpest part of the frame (so shallow depth of field reads right)
  role     subject  = in focus and big enough to matter
           background = present but small or soft
  category people | animals | people+animals | scene (no person or animal subject)

The GPU part needs the `analyze` extra (torch + transformers). Everything above the
`Models` class is plain numpy and unit-tested without a GPU.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import db
from .labels import (ANIMAL_QUERIES, COCO_ANIMALS, NOT_ANIMALS, SCENE_TEMPLATES, SCENES, SPECIES,
                     SPECIES_TEMPLATES)

from .analyze_version import ANALYZE_VERSION, FACE_VERSION  # noqa: E402,F401
TILE = 32


class AnalyzeError(Exception):
    pass


# ---------------------------------------------------------------- focus (numpy only)

def tile_sharpness(gray: np.ndarray, tile: int = TILE) -> np.ndarray:
    """Mean squared Laplacian per tile, after a 3x3 box blur that tames sensor noise."""
    g = gray.astype(np.float32)
    b = (g[:-2, :-2] + g[:-2, 1:-1] + g[:-2, 2:] + g[1:-1, :-2] + g[1:-1, 1:-1] + g[1:-1, 2:]
         + g[2:, :-2] + g[2:, 1:-1] + g[2:, 2:]) / 9.0
    lap = b[:-2, 1:-1] + b[2:, 1:-1] + b[1:-1, :-2] + b[1:-1, 2:] - 4.0 * b[1:-1, 1:-1]
    e = lap * lap
    h, w = e.shape[0] // tile, e.shape[1] // tile
    if h == 0 or w == 0:
        return np.array([[float(e.mean())]], dtype=np.float32)
    return e[: h * tile, : w * tile].reshape(h, tile, w, tile).mean(axis=(1, 3))


def frame_reference(tiles: np.ndarray) -> float:
    """Sharpness of the in-focus plane: the 98th percentile tile."""
    return float(np.percentile(tiles, 98))


def region_sharpness(tiles: np.ndarray, box: list[float], width: int, height: int, tile: int = TILE) -> float:
    """90th-percentile tile inside a normalised box (eyes and edges, not the whole body)."""
    x0, y0, x1, y1 = box
    c0, r0 = int(x0 * width // tile), int(y0 * height // tile)
    c1 = max(c0 + 1, int(np.ceil(x1 * width / tile)))
    r1 = max(r0 + 1, int(np.ceil(y1 * height / tile)))
    sub = tiles[r0:r1, c0:c1]
    return float(np.percentile(sub, 90)) if sub.size else 0.0


# ---------------------------------------------------------------- boxes and roles

def iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def merge_boxes(dets: list[dict], thresh: float = 0.5) -> list[dict]:
    """Greedy NMS across detectors: keep the highest-scoring box of each overlapping group."""
    kept: list[dict] = []
    for d in sorted(dets, key=lambda d: -d["score"]):
        if all(iou(d["box"], k["box"]) < thresh for k in kept):
            kept.append(d)
    return kept


def drop_containers(dets: list[dict], cover: float = 0.85) -> list[dict]:
    """Drop a box that wraps another box (subject + its flower, or a whole flock): keep the tight ones."""
    def inside(inner, outer):
        ix = max(0.0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
        iy = max(0.0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
        area = (inner[2] - inner[0]) * (inner[3] - inner[1])
        return area > 0 and ix * iy / area >= cover
    return [d for d in dets if not any(o is not d and inside(o["box"], d["box"])
                                       and (o["box"][2] - o["box"][0]) * (o["box"][3] - o["box"][1])
                                       < (d["box"][2] - d["box"][0]) * (d["box"][3] - d["box"][1])
                                       for o in dets)]


def drop_people_as_animals(animals: list[dict], people: list[dict], thresh: float = 0.6) -> list[dict]:
    """Open-vocab 'a mammal' happily matches humans; a box that is mostly a person is not an animal."""
    return [a for a in animals if all(iou(a["box"], p["box"]) < thresh for p in people)]


def assign_roles(dets: list[dict], tiles: np.ndarray, width: int, height: int, cfg: dict) -> float:
    """Annotate each detection with area, sharp_rel, in_focus, role. Returns the frame reference."""
    ref = frame_reference(tiles)
    for d in dets:
        x0, y0, x1, y1 = d["box"]
        d["area"] = round((x1 - x0) * (y1 - y0), 5)
        rel = region_sharpness(tiles, d["box"], width, height) / ref if ref > 0 else 0.0
        d["sharp_rel"] = round(rel, 3)
        d["in_focus"] = rel >= cfg["focus_ratio"]
        d["role"] = decide_role(d, cfg)
    return ref


def decide_role(d: dict, cfg: dict) -> str:
    """subject = in focus and big enough; a person filling much of the frame is a subject even if soft."""
    x0, y0, x1, y1 = d["box"]
    if d["kind"] == "person":
        if d["area"] >= cfg["person_dominant_area"] or (y1 - y0) >= cfg["person_dominant_height"]:
            return "subject"
        big = d["area"] >= cfg["person_subject_area"] or (y1 - y0) >= cfg["person_subject_height"]
    else:
        big = d["area"] >= cfg["animal_subject_area"]
    return "subject" if d["in_focus"] and big else "background"


def rescore(con, cfg) -> int:
    """Re-apply role rules to stored detections (no images needed). Returns rows whose category changed."""
    acfg = cfg["analyze"]
    changed = 0
    for a in con.execute("SELECT photo_id, category, detections FROM analysis").fetchall():
        dets = json.loads(a["detections"])
        for d in dets:
            d["role"] = decide_role(d, acfg)
        s = summarize(dets)
        con.execute(
            "UPDATE analysis SET category = ?, people_role = ?, animal_role = ?, people_in_focus = ?, "
            "detections = ? WHERE photo_id = ?",
            (s["category"], s["people_role"], s["animal_role"], s["people_in_focus"], json.dumps(dets), a["photo_id"]))
        changed += s["category"] != a["category"]
    con.commit()
    return changed


def summarize(dets: list[dict]) -> dict:
    people = [d for d in dets if d["kind"] == "person"]
    animals = [d for d in dets if d["kind"] == "animal"]

    def role(items: list[dict]) -> str:
        if any(d["role"] == "subject" for d in items):
            return "subject"
        return "background" if items else "none"

    p_role, a_role = role(people), role(animals)
    if p_role == "subject" and a_role == "subject":
        category = "people+animals"
    elif p_role == "subject":
        category = "people"
    elif a_role == "subject":
        category = "animals"
    else:
        category = "scene"
    species: dict[str, dict] = {}
    for a in animals:
        name = a.get("species") or a["label"]
        s = species.setdefault(name, {"name": name, "group": a.get("group"), "score": 0.0, "count": 0,
                                      "in_focus": False})
        s["count"] += 1
        s["score"] = round(max(s["score"], a.get("species_score", a["score"])), 3)
        s["in_focus"] = s["in_focus"] or a["in_focus"]
    return {
        "category": category,
        "people": len(people),
        "people_in_focus": sum(d["in_focus"] for d in people),
        "people_role": p_role,
        "largest_person": max((d["area"] for d in people), default=0.0),
        "animals": len(animals),
        "animal_role": a_role,
        "species": sorted(species.values(), key=lambda s: (-s["count"], -s["score"])),
    }


def needs_analysis(row, arow) -> bool:
    return (arow is None or arow["version"] != ANALYZE_VERSION
            or arow["src_size"] != row["size"] or arow["src_mtime"] != row["mtime"])


# ---------------------------------------------------------------- image loading (CPU)

def load_image(row, size: int):
    """Decode at `size` px long side in sRGB → (PIL image, grayscale uint8 array)."""
    import pyvips
    from PIL import Image

    src = str(Path(row["root"]) / row["path"])
    im = pyvips.Image.thumbnail(src, size, height=size, export_profile="srgb")
    if im.hasalpha():
        im = im.flatten(background=[255, 255, 255])
    if im.bands == 1:
        im = im.colourspace("srgb")
    if im.format != "uchar":
        im = im.cast("uchar")
    arr = im.numpy()
    gray = (arr[..., 0] * 0.299 + arr[..., 1] * 0.587 + arr[..., 2] * 0.114).astype(np.uint8)
    return Image.fromarray(arr), gray


# ---------------------------------------------------------------- models (GPU)

class Models:
    def __init__(self, cfg: dict):
        import torch
        from transformers import (AutoImageProcessor, AutoModel, AutoModelForObjectDetection,
                                  AutoModelForZeroShotObjectDetection, AutoProcessor)
        from transformers.utils import logging as hf_logging

        hf_logging.set_verbosity_error()
        self.cfg = cfg
        self.torch = torch
        device = cfg["device"]
        if device.startswith("cuda"):
            if not torch.cuda.is_available():
                raise AnalyzeError("CUDA not available; pass --device cpu")
            idx = torch.device(device).index or 0
            free, total = torch.cuda.mem_get_info(idx)
            need = cfg["max_vram_gb"] * 2**30
            if free < need:
                raise AnalyzeError(f"only {free / 2**30:.1f} GB GPU memory free, need {cfg['max_vram_gb']} GB "
                                   "(lower [analyze] max_vram_gb or use --device cpu)")
            torch.cuda.set_per_process_memory_fraction(need / total, idx)
            self.dtype = torch.float16
        else:
            self.dtype = torch.float32
        self.device = device
        self.det_proc = AutoImageProcessor.from_pretrained(cfg["person_model"])
        self.det = AutoModelForObjectDetection.from_pretrained(cfg["person_model"], dtype=self.dtype).to(device).eval()
        self.owl_proc = AutoProcessor.from_pretrained(cfg["animal_model"])
        self.owl = AutoModelForZeroShotObjectDetection.from_pretrained(cfg["animal_model"], dtype=self.dtype).to(device).eval()
        self.clip = AutoModel.from_pretrained(cfg["clip_model"], dtype=self.dtype).to(device).eval()
        self.proc = AutoProcessor.from_pretrained(cfg["clip_model"])
        self.species = {**SPECIES, **cfg["species_extra"]}
        self.species_names = list(self.species) + NOT_ANIMALS  # negatives last
        self.scene_names = SCENES + list(cfg["scenes_extra"])
        self.species_text = self._text(self.species_names, SPECIES_TEMPLATES)
        self.scene_text = self._text(self.scene_names, SCENE_TEMPLATES)

    def _features(self, out):
        t = out if self.torch.is_tensor(out) else out.pooler_output
        return t / t.norm(dim=-1, keepdim=True)

    def _text(self, names: list[str], templates: list[str]):
        with self.torch.no_grad():
            per_template = []
            for tpl in templates:
                tok = self.proc(text=[tpl.format(n) for n in names], return_tensors="pt", padding=True).to(self.device)
                per_template.append(self._features(self.clip.get_text_features(**tok)))
            t = self.torch.stack(per_template).mean(0)
            return t / t.norm(dim=-1, keepdim=True)

    def _boxes(self, result, labels) -> list[dict]:
        return [{"score": float(sc), "label": labels(int(lb)),
                 "box": dict(zip(("xmin", "ymin", "xmax", "ymax"), (float(v) for v in bx)))}
                for sc, lb, bx in zip(result["scores"], result["labels"], result["boxes"])]

    def _detect(self, images) -> list[list[dict]]:
        """COCO detector (people + common animals), boxes in pixels of each image."""
        with self.torch.no_grad():
            inputs = self.det_proc(images=images, return_tensors="pt").to(self.device)
            inputs["pixel_values"] = inputs["pixel_values"].to(self.dtype)
            out = self.det(**inputs)
            sizes = [(im.height, im.width) for im in images]
            res = self.det_proc.post_process_object_detection(out, threshold=self.cfg["person_score"],
                                                              target_sizes=sizes)
        names = self.det.config.id2label
        return [self._boxes(r, lambda i: names[i]) for r in res]

    def _detect_animals(self, images) -> list[list[dict]]:
        """OWLv2 with broad animal queries. OWLv2 pads to a square, so boxes scale by the long side."""
        with self.torch.no_grad():
            inputs = self.owl_proc(text=[ANIMAL_QUERIES] * len(images), images=images, return_tensors="pt").to(self.device)
            inputs["pixel_values"] = inputs["pixel_values"].to(self.dtype)
            out = self.owl(**inputs)
            sizes = [(max(im.size), max(im.size)) for im in images]
            res = self.owl_proc.post_process_grounded_object_detection(
                out, threshold=self.cfg["animal_score"], target_sizes=sizes)
        return [self._boxes(r, lambda i: ANIMAL_QUERIES[i]) for r in res]

    def _image_features(self, images):
        with self.torch.no_grad():
            px = self.proc(images=images, return_tensors="pt")["pixel_values"].to(self.device, self.dtype)
            return self._features(self.clip.get_image_features(pixel_values=px))

    def run(self, images) -> list[dict]:
        """Detections (normalised boxes, species filled in), scenes and embedding per image."""
        cfg = self.cfg
        n = len(images)
        persons = self._detect(images)
        owl = self._detect_animals(images)
        results = []
        crops, crop_ref = [], []
        for i, im in enumerate(images):
            W, H = im.size

            def norm(b):
                return [round(b["xmin"] / W, 4), round(b["ymin"] / H, 4), round(b["xmax"] / W, 4),
                        round(b["ymax"] / H, 4)]

            people = [{"kind": "person", "label": "person", "score": round(d["score"], 3), "box": norm(d["box"])}
                      for d in persons[i] if d["label"] == "person"]
            animals = [{"kind": "animal", "label": d["label"], "score": round(d["score"], 3), "box": norm(d["box"])}
                       for d in persons[i] if d["label"] in COCO_ANIMALS and d["score"] >= cfg["person_score"]]
            animals += [{"kind": "animal", "label": d["label"].removeprefix("a ").removeprefix("an "),
                         "score": round(d["score"], 3), "box": norm(d["box"])} for d in owl[i]]
            animals = drop_containers(drop_people_as_animals(merge_boxes(animals), people))
            dets = people + animals
            for d in animals:
                x0, y0, x1, y1 = d["box"]
                pw, ph = (x1 - x0) * 0.15, (y1 - y0) * 0.15
                box = (max(0, (x0 - pw) * W), max(0, (y0 - ph) * H), min(W, (x1 + pw) * W), min(H, (y1 + ph) * H))
                if box[2] - box[0] >= 24 and box[3] - box[1] >= 24:
                    crops.append(im.crop(tuple(int(v) for v in box)))
                    crop_ref.append(d)
                elif d["score"] < 0.75:  # too small to verify with CLIP: only trust a confident detector
                    d["drop"] = True
            results.append({"detections": dets})

        for start in range(0, len(crops), 32):
            feats = self._image_features(crops[start : start + 32])
            probs = (100 * feats @ self.species_text.T).softmax(-1)
            for d, row in zip(crop_ref[start : start + 32], probs):
                j = int(row.argmax())
                name = self.species_names[j]
                if name not in self.species:  # closer to a flower / rock / statue than to any animal
                    d["drop"] = True
                    continue
                d["species"] = name
                d["group"] = self.species[name]
                d["species_score"] = round(float(row[j]), 3)
        for r in results:
            r["detections"] = [d for d in r["detections"] if not d.get("drop")]

        feats = self._image_features(images)
        probs = (100 * feats @ self.scene_text.T).softmax(-1)
        for r, f, row in zip(results, feats, probs):
            top = row.topk(3)
            r["scenes"] = [{"name": self.scene_names[int(j)], "score": round(float(p), 3)}
                           for p, j in zip(top.values, top.indices) if float(p) >= 0.08]
            r["embedding"] = f.to(self.torch.float16).cpu().numpy().tobytes()
            r["dim"] = int(f.shape[-1])
        return results


# ---------------------------------------------------------------- orchestration

_UPSERT = """
INSERT INTO analysis (photo_id, version, src_size, src_mtime, category, people, people_in_focus, people_role,
                      largest_person, animals, animal_role, species, scenes, sharpness, detections, analyzed_at)
VALUES (:photo_id, :version, :src_size, :src_mtime, :category, :people, :people_in_focus, :people_role,
        :largest_person, :animals, :animal_role, :species, :scenes, :sharpness, :detections, :analyzed_at)
ON CONFLICT(photo_id) DO UPDATE SET
  version = excluded.version, src_size = excluded.src_size, src_mtime = excluded.src_mtime,
  category = excluded.category, people = excluded.people, people_in_focus = excluded.people_in_focus,
  people_role = excluded.people_role, largest_person = excluded.largest_person, animals = excluded.animals,
  animal_role = excluded.animal_role, species = excluded.species, scenes = excluded.scenes,
  sharpness = excluded.sharpness, detections = excluded.detections, analyzed_at = excluded.analyzed_at
"""


def pending(con, rows, force: bool = False) -> list:
    done = {r["photo_id"]: r for r in con.execute("SELECT photo_id, version, src_size, src_mtime FROM analysis")}
    return [r for r in rows if force or needs_analysis(r, done.get(r["id"]))]


def analyze_rows(con, cfg, rows, on_batch=None) -> dict:
    acfg = cfg["analyze"]
    try:
        os.nice(5)  # decode threads yield to interactive work on the server
    except OSError:
        pass
    models = Models(acfg)
    stats = {"analyzed": 0, "errors": []}
    size, batch = acfg["size"], max(1, acfg["batch"])
    chunks = [rows[i : i + batch] for i in range(0, len(rows), batch)]

    def load(row):
        try:
            return row, load_image(row, size), None
        except Exception as e:  # unreadable file: report, keep going
            return row, None, e

    with ThreadPoolExecutor(max_workers=max(1, acfg["workers"])) as pool:
        ahead = [pool.submit(load, r) for r in chunks[0]] if chunks else []
        for ci in range(len(chunks)):
            loaded = [f.result() for f in ahead]
            ahead = [pool.submit(load, r) for r in chunks[ci + 1]] if ci + 1 < len(chunks) else []
            ok = [(r, img) for r, img, e in loaded if e is None]
            stats["errors"] += [(r["path"], str(e)) for r, img, e in loaded if e is not None]
            if ok:
                outs = models.run([img[0] for _, img in ok])
                stamp = db.now()
                for (row, (pil, gray)), out in zip(ok, outs):
                    tiles = tile_sharpness(gray)
                    ref = assign_roles(out["detections"], tiles, pil.width, pil.height, acfg)
                    s = summarize(out["detections"])
                    con.execute(_UPSERT, {
                        **s, "photo_id": row["id"], "version": ANALYZE_VERSION, "src_size": row["size"],
                        "src_mtime": row["mtime"], "species": json.dumps(s["species"]),
                        "scenes": json.dumps(out["scenes"]), "sharpness": round(ref, 2),
                        "detections": json.dumps(out["detections"]), "analyzed_at": stamp,
                    })
                    con.execute(
                        "INSERT INTO embeddings (photo_id, model, dim, vec) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(photo_id) DO UPDATE SET model = excluded.model, dim = excluded.dim, vec = excluded.vec",
                        (row["id"], acfg["clip_model"], out["dim"], out["embedding"]),
                    )
                con.commit()
                stats["analyzed"] += len(ok)
            if on_batch:
                on_batch(len(loaded))
    return stats


def draw_overlay(row, arow, out: Path, size: int = 1600) -> Path:
    """Write a JPEG with every detection boxed: green = subject, orange = background."""
    from PIL import ImageDraw

    pil, _ = load_image(row, size)
    d = ImageDraw.Draw(pil)
    W, H = pil.size
    for det in json.loads(arow["detections"]):
        x0, y0, x1, y1 = det["box"]
        colour = (40, 220, 90) if det["role"] == "subject" else (255, 150, 30)
        d.rectangle([x0 * W, y0 * H, x1 * W, y1 * H], outline=colour, width=4)
        name = det.get("species") or det["label"]
        text = f"{name} {det['score']:.2f} {det['role']} sharp {det['sharp_rel']:.2f}"
        tw = d.textlength(text)
        d.rectangle([x0 * W, max(0, y0 * H - 14), x0 * W + tw + 6, max(14, y0 * H)], fill=colour)
        d.text((x0 * W + 3, max(0, y0 * H - 13)), text, fill=(0, 0, 0))
    pil.save(out, quality=88)
    return out


# ---------------------------------------------------------------- face visibility (YuNet, CPU)

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")


def face_candidates(con) -> list:
    """Every photo that could be staged (no person as the subject), not yet face-checked at this version."""
    return con.execute(
        "SELECT p.*, a.detections FROM photos p JOIN analysis a ON a.photo_id = p.id "
        "LEFT JOIN faces f ON f.photo_id = p.id "
        "WHERE p.missing = 0 AND a.people_role != 'subject' AND (f.version IS NULL OR f.version != ?)",
        (FACE_VERSION,)).fetchall()


def yunet_path() -> Path:
    p = Path("~/.cache/darkroom/models/face_detection_yunet_2023mar.onnx").expanduser()
    if not p.exists():
        import urllib.request

        p.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(YUNET_URL, p)
    return p


def person_boxes(row, acfg) -> list[tuple[int, int, int, int]]:
    """Background people big enough that their face could be >= min_face_px, as original-pixel boxes."""
    W, H = row["width"], row["height"]
    out = []
    for d in json.loads(row["detections"]):
        if d["kind"] != "person":
            continue
        x0, y0, x1, y1 = d["box"]
        if max((y1 - y0) * H, (x1 - x0) * W) * acfg["face_to_body"] < acfg["min_face_px"]:
            continue
        pw, ph = (x1 - x0) * 0.1, (y1 - y0) * 0.1
        out.append((int(max(0, (x0 - pw) * W)), int(max(0, (y0 - ph) * H)),
                    int(min(W, (x1 + pw) * W)), int(min(H, (y1 + ph) * H))))
    return out


def find_faces(row, acfg, detector_factory) -> tuple[int, list[dict]]:
    """Whole frame at analysis size + each sizeable person cropped from the original (max 1600 px).

    Returns (regions checked, faces) with face height in original pixels.
    """
    import cv2
    import pyvips

    src = str(Path(row["root"]) / row["path"])
    W, H = row["width"], row["height"]
    regions = []
    full = pyvips.Image.thumbnail(src, acfg["size"], height=acfg["size"], export_profile="srgb")
    regions.append((full, W / full.width, "frame"))
    boxes = person_boxes(row, acfg)
    if boxes:
        orig = pyvips.Image.new_from_file(src, access="random").autorot()
        for x0, y0, x1, y1 in boxes:
            c = orig.crop(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
            scale = min(1.0, 1600 / max(c.width, c.height))
            if scale < 1:
                c = c.resize(scale)
            regions.append((c, 1 / scale, "person"))
    faces = []
    for im, to_orig, where in regions:
        if im.hasalpha():
            im = im.flatten()
        if im.bands == 1:
            im = im.colourspace("srgb")
        arr = np.ascontiguousarray(im.cast("uchar").numpy()[..., :3][..., ::-1])  # RGB -> BGR
        det = detector_factory()
        det.setInputSize((arr.shape[1], arr.shape[0]))
        _, found = det.detect(arr)
        for f in ([] if found is None else found):
            h_px = float(f[3]) * to_orig
            faces.append({"where": where, "score": round(float(f[14]), 3), "face_px": round(h_px),
                          "visible": h_px >= acfg["min_face_px"]})
    return len(regions), faces


def check_faces(con, cfg, rows, on_photo=None) -> dict:
    import threading

    import cv2

    acfg = cfg["analyze"]
    model = str(yunet_path())
    local = threading.local()

    def detector():
        if not hasattr(local, "det"):
            local.det = cv2.FaceDetectorYN.create(model, "", (320, 320), acfg["face_score"])
        return local.det

    def one(row):
        try:
            return row, find_faces(row, acfg, detector), None
        except Exception as e:
            return row, None, e

    stats = {"checked": 0, "visible": 0, "errors": []}
    with ThreadPoolExecutor(max_workers=max(1, acfg["workers"])) as pool:
        for row, res, err in pool.map(one, rows):
            if err is not None:
                stats["errors"].append((row["path"], str(err)))
                continue
            regions, faces = res
            visible = sum(f["visible"] for f in faces)
            con.execute(
                "INSERT INTO faces (photo_id, version, people_checked, visible, details, checked_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(photo_id) DO UPDATE SET version=excluded.version, people_checked=excluded.people_checked, "
                "visible=excluded.visible, details=excluded.details, checked_at=excluded.checked_at",
                (row["id"], FACE_VERSION, regions - 1, visible, json.dumps(faces), db.now()))
            con.commit()
            stats["checked"] += 1
            stats["visible"] += visible > 0
            if on_photo:
                on_photo()
    return stats
