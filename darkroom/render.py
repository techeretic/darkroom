"""Render web sizes, wallpapers, share cards and a privacy-scrubbed original.

Output layout, per photo:  <out>/p/<public_id>/<hash>/
    w480.avif w480.webp ... w3840.webp   web sizes (no metadata at all)
    wall-3840x2160.jpg ...               wallpapers (credit + licence only)
    og.jpg                               1200x630 social card (no metadata)
    original.jpg                         full size, curated EXIF + credit + licence
    build.json                           what was made, read back by the manifest

<hash> covers the source bytes and the render/privacy settings, so any change
produces a new folder and every published file can be cached forever.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import shutil
import subprocess
from pathlib import Path

RENDER_VERSION = 1
BIG = 10_000_000


class RenderError(Exception):
    pass


def _pyvips():
    import pyvips

    return pyvips


def fingerprint(cfg) -> str:
    blob = json.dumps({"v": RENDER_VERSION, "render": cfg["render"], "privacy": cfg["privacy"]}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def source_hash(path: Path, fp: str) -> str:
    h = hashlib.sha256(fp.encode())
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:10]


def _wh(spec: str) -> tuple[int, int]:
    w, h = spec.lower().split("x")
    return int(w), int(h)


def _srgb8(im):
    if im.hasalpha():
        im = im.flatten(background=[255] * (im.bands - 1))
    if im.format != "uchar" or im.bands != 3 or im.interpretation != "srgb":
        im = im.colourspace("srgb")
    if im.format != "uchar":
        im = im.cast("uchar")
    return im


def _thumb(src: Path, width: int, height: int = BIG, **kw):
    pyvips = _pyvips()
    return _srgb8(pyvips.Image.thumbnail(str(src), width, height=height, size="down", export_profile="srgb", **kw))


def _save(im, path: Path, **opts) -> None:
    """Save with *all* metadata dropped (libvips >= 8.15 `keep`, older `strip`)."""
    pyvips = _pyvips()
    try:
        im.write_to_file(str(path), keep=0, **opts)
    except pyvips.Error as e:
        if "keep" not in str(e):
            raise
        im.write_to_file(str(path), strip=True, **opts)


def _buffer(im, suffix: str, **opts) -> bytes:
    pyvips = _pyvips()
    try:
        return im.write_to_buffer(suffix, keep=0, **opts)
    except pyvips.Error as e:
        if "keep" not in str(e):
            raise
        return im.write_to_buffer(suffix, strip=True, **opts)


def display_size(src: Path) -> tuple[int, int]:
    im = _pyvips().Image.new_from_file(str(src))
    w, h = im.width, im.height
    if im.get_typeof("orientation") and im.get("orientation") in (5, 6, 7, 8):
        w, h = h, w
    return w, h


def crop_to(src: Path, W: int, H: int, tw: int, th: int, focus: tuple[float, float] | None):
    """Exactly tw x th, never upscaled. Attention-based unless a focal point is given."""
    if focus is not None:
        s = max(tw / W, th / H)
        rw = min(W, math.ceil(W * s) + 2)
        im = _thumb(src, rw)
        if im.width >= tw and im.height >= th:
            fx, fy = focus
            left = min(max(round(fx * im.width - tw / 2), 0), im.width - tw)
            top = min(max(round(fy * im.height - th / 2), 0), im.height - th)
            return im.crop(left, top, tw, th)
    return _thumb(src, tw, th, crop="attention")


def _exiftool(args: list[str]) -> None:
    proc = subprocess.run(["exiftool", "-q", "-q", *args], capture_output=True, text=True)
    if proc.returncode:
        raise RenderError(f"exiftool failed: {proc.stderr.strip() or proc.stdout.strip()}")


def rights_args(cfg) -> list[str]:
    p = cfg["privacy"]
    args: list[str] = []
    if p["artist"]:
        args += [f"-Artist={p['artist']}", f"-XMP-dc:Creator={p['artist']}"]
    if p["copyright"]:
        args += [f"-Copyright={p['copyright']}", f"-XMP-dc:Rights={p['copyright']}"]
    if p["license_url"]:
        args += ["-XMP-xmpRights:Marked=True", f"-XMP-xmpRights:WebStatement={p['license_url']}",
                 f"-XMP-cc:License={p['license_url']}"]
    return args


# Tags that must never appear in anything we publish.
_PRIVATE_TAGS = ["-GPS:all", "-XMP-exif:GPS*", "-SerialNumber", "-InternalSerialNumber",
                 "-LensSerialNumber", "-OwnerName", "-CameraOwnerName", "-XMP-xmpMM:all",
                 "-XMP-crs:all", "-XMP-photoshop:all"]


def privacy_leaks(folder: Path) -> list[str]:
    """Return 'file: tag' for every private tag found under folder (should be empty)."""
    proc = subprocess.run(
        ["exiftool", "-json", "-q", "-r", "-a", "-G1", "-n", *_PRIVATE_TAGS, str(folder)],
        capture_output=True, text=True,
    )
    if not proc.stdout.strip():
        return []
    leaks = []
    for item in json.loads(proc.stdout):
        name = Path(item.pop("SourceFile")).name
        leaks += [f"{name}: {tag}" for tag in item]
    return leaks


def build_photo(src: Path, out_root: Path, public_id: str, cfg, focus: tuple[float, float] | None = None) -> dict:
    r, q = cfg["render"], cfg["render"]["quality"]
    fp = fingerprint(cfg)
    h = source_hash(src, fp + json.dumps(focus))  # a new focal point means new crops, new folder
    photo_dir = out_root / "p" / public_id
    final = photo_dir / h
    if (final / "build.json").is_file():
        return json.loads((final / "build.json").read_text())
    tmp = photo_dir / f"{h}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        W, H = display_size(src)
        widths = sorted({min(w, W) for w in r["widths"]})
        base = _thumb(src, widths[-1]).copy_memory()
        for w in widths:
            im = base if w >= base.width else base.thumbnail_image(w, height=BIG)
            for fmt in r["formats"]:
                if fmt == "avif":
                    _save(im, tmp / f"w{w}.avif", Q=q["avif"], compression="av1", effort=r["avif_effort"])
                elif fmt == "webp":
                    _save(im, tmp / f"w{w}.webp", Q=q["webp"], effort=4)
                elif fmt == "jpg":
                    _save(im, tmp / f"w{w}.jpg", Q=q["jpeg"], optimize_coding=True, interlace=True)
                else:
                    raise RenderError(f"unknown format {fmt!r}")

        walls: dict[str, str] = {}
        for name, spec in r["wallpapers"].items():
            tw, th = _wh(spec)
            if W < tw or H < th:
                continue  # never upscale a wallpaper
            fn = f"wall-{tw}x{th}.jpg"
            _save(crop_to(src, W, H, tw, th, focus), tmp / fn, Q=q["wallpaper"], optimize_coding=True, interlace=True)
            walls[name] = fn

        og = None
        ow, oh = _wh(r["og"])
        if W >= ow and H >= oh:
            _save(crop_to(src, W, H, ow, oh, focus), tmp / "og.jpg", Q=q["jpeg"], optimize_coding=True)
            og = "og.jpg"

        small = base.thumbnail_image(r["lqip_width"], height=BIG)
        lqip = "data:image/webp;base64," + base64.b64encode(_buffer(small, ".webp", Q=40)).decode()
        color = "#" + "".join(f"{round(small[i].avg()):02x}" for i in range(3))

        original = tmp / "original.jpg"
        keep = [f"-{t}" for t in cfg["privacy"]["keep_exif"]]
        if src.suffix.lower() in (".jpg", ".jpeg"):
            # Lossless: same JPEG data, metadata rebuilt from an allow-list.
            _exiftool(["-all=", "-tagsFromFile", "@", *keep, "-ICC_Profile", "-Orientation",
                       *rights_args(cfg), "-o", str(original), str(src)])
        else:
            _save(_thumb(src, W), original, Q=95, optimize_coding=True)
            _exiftool(["-overwrite_original", "-tagsFromFile", str(src), *keep, *rights_args(cfg), str(original)])
        if walls and rights_args(cfg):
            _exiftool(["-overwrite_original", *rights_args(cfg), *[str(tmp / f) for f in walls.values()]])

        leaks = privacy_leaks(tmp)
        if leaks:
            raise RenderError("private metadata survived rendering: " + "; ".join(leaks[:5]))

        result = {
            "hash": h, "fp": fp, "width": W, "height": H, "widths": widths, "formats": list(r["formats"]),
            "wallpapers": walls, "og": og, "lqip": lqip, "color": color,
            "original": {"file": "original.jpg", "bytes": original.stat().st_size},
            "bytes": sum(f.stat().st_size for f in tmp.iterdir()),
        }
        (tmp / "build.json").write_text(json.dumps(result, indent=1))
        tmp.rename(final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    for old in photo_dir.iterdir():
        if old != final:
            shutil.rmtree(old, ignore_errors=True)
    return result


def needs_build(row, cfg, out_root: Path) -> bool:
    if not row["build"]:
        return True
    b = json.loads(row["build"])
    if b.get("fp") != fingerprint(cfg) or b.get("src_size") != row["size"] or b.get("src_mtime") != row["mtime"]:
        return True
    if b.get("focus") != ([row["focus_x"], row["focus_y"]] if row["focus_x"] is not None else None):
        return True
    return not (out_root / "p" / row["public_id"] / b["hash"] / "build.json").is_file()


def build_rows(con, cfg, rows, jobs: int = 1, force: bool = False, on_done=None) -> dict:
    """Render every row that needs it, `jobs` photos at a time. Returns counts and errors."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from . import db

    out = cfg.out_dir
    todo = [r for r in rows if force or needs_build(r, cfg, out)]
    stats = {"todo": len(todo), "built": 0, "skipped": len(rows) - len(todo), "bytes": 0, "errors": []}

    def work(r):
        src = Path(r["root"]) / r["path"]
        focus = (r["focus_x"], r["focus_y"]) if r["focus_x"] is not None else None
        try:
            if force:
                shutil.rmtree(out / "p" / r["public_id"], ignore_errors=True)
            return r, build_photo(src, out, r["public_id"], cfg, focus), None
        except Exception as e:  # reported per photo; one bad file must not stop the batch
            return r, None, e

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for fut in as_completed([pool.submit(work, r) for r in todo]):
            r, res, err = fut.result()
            if err is not None:
                stats["errors"].append((r["path"], str(err)))
            else:
                res = {**res, "src_size": r["size"], "src_mtime": r["mtime"],
                       "focus": [r["focus_x"], r["focus_y"]] if r["focus_x"] is not None else None}
                con.execute("UPDATE photos SET build = ?, built_at = ? WHERE id = ?",
                            (json.dumps(res), db.now(), r["id"]))
                con.commit()
                stats["built"] += 1
                stats["bytes"] += res["bytes"]
            if on_done:
                on_done(r, err)
    return stats
