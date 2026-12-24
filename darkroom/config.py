"""Configuration: defaults merged with a TOML file."""

from __future__ import annotations

import copy
import glob
import os
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "sources": {
        # Folders of edited exports. Year folders (2024/...) and event folders become albums.
        "roots": [],
        "include": ["*.jpg", "*.jpeg", "*.tif", "*.tiff"],
        # Matched against each file and folder *name* (not the full path).
        "exclude": ["_gsdata_", ".*", "@eaDir", "#recycle", "*.tmp"],
        # Lightroom Classic catalogs (globs allowed). Read from a temporary copy, never in place.
        "lightroom": [],
        "lightroom_exclude": [],
    },
    "albums": {
        # Map folder globs (relative to a root, e.g. "2025/*_Alaska") to an album title.
        "overrides": {},
    },
    "render": {
        "widths": [480, 960, 1600, 2560, 3840],
        "formats": ["avif", "webp"],
        "quality": {"avif": 55, "webp": 80, "jpeg": 88, "wallpaper": 92},
        "avif_effort": 4,
        "wallpapers": {"desktop": "3840x2160", "ultrawide": "5120x2160", "phone": "1290x2796"},
        "og": "1200x630",
        "lqip_width": 24,
        "jobs": 3,
    },
    "privacy": {
        # Everything else (GPS, serial numbers, owner, XMP history, Lightroom settings) is dropped.
        "keep_exif": [
            "Make", "Model", "LensModel", "FNumber", "ExposureTime", "ISO",
            "FocalLength", "DateTimeOriginal",
        ],
        "artist": "",
        "copyright": "",
        "license": "CC-BY-4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
    },
    "exif": {
        "camera_names": {
            "ILCE-9M3": "Sony α9 III",
            "ILCE-7RM5": "Sony α7R V",
            "ILCE-7RM4": "Sony α7R IV",
            "ILCE-7M4": "Sony α7 IV",
            "ILCE-1": "Sony α1",
            "ILCE-1M2": "Sony α1 II",
        },
    },
    "r2": {
        "bucket": "photos",
        "endpoint": "",  # https://<account id>.r2.cloudflarestorage.com
        "cdn": "https://img.example.com",
        "prefix": "p",
        "upload_jobs": 8,
        "keep_unknown": True,  # leave alone published photos this database has never heard of
    },
    "paths": {
        "state": "~/.local/share/darkroom",  # SQLite database
        "out": "",  # rendered files; default <state>/out
    },
    "site": {
        "manifest_dir": "./manifest",
    },
    "cull": {
        "burst_gap_s": 30,  # consecutive frames at most this far apart can be one burst
        "burst_sim": 0.92,  # CLIP cosine similarity between every two frames of a burst
        "dup_sim": 0.96,  # near-duplicates in the same album, however far apart in time
        "layout_min": 0.75,  # ...and at least this alike in 32x32 greyscale layout (same composition)
        "keeper_sharp": 0.85,  # keeper candidates: subject at least this sharp vs the group's sharpest
        "repeat_sim": 0.88,  # repeats (preview --repeats): same scene shot again, minutes or days apart...
        "repeat_layout": 0.60,  # ...and a similar composition; looser than burst / near-dup, for human review
    },
    "review": {
        "dir": "",  # review screens; default <state>/review
        "presets": {},  # extra presets, e.g. { sunsets = { scene = "sunset", people = "hidden" } }
    },
    "captions": {
        "backend": "openai",  # openai (any OpenAI-compatible endpoint with image input); or use export / import
        "url": "",  # e.g. http://127.0.0.1:8000/v1 for a local server, or a hosted API base URL
        "model": "",
        "api_key_env": "DARKROOM_CAPTION_API_KEY",  # read from the environment, never from this file
        "style": "",  # optional voice / style guide (Markdown), added after the built-in rules
        "banned": [],  # extra phrases that fail lint
        "max_chars": 320,
        "image_width": 1024,  # long side of the metadata-free JPEG sent to the backend
        "temperature": 0.7,
        "max_tokens": 600,  # room for reasoning models to think before they answer
        "extra": {},  # extra request fields, e.g. { reasoning_effort = "low" }
        "timeout_s": 120,
    },
    "tags": {
        # slug = label, in the order a site lists them. Replacing it replaces the whole list.
        "vocabulary": {
            "animals": "Animals", "birds": "Birds", "macro": "Macro", "flowers": "Flowers", "plants": "Plants",
            "water": "Water", "coast": "Ocean & coast", "lakes-rivers": "Lakes & rivers", "waterfalls": "Waterfalls",
            "mountains": "Mountains", "desert": "Desert", "forest": "Forest", "snow": "Snow",
            "night-sky": "Night sky", "sunset-sunrise": "Sunset & sunrise", "city": "City", "vehicles": "Vehicles",
            "trains": "Trains",
        },
        # a tag -> tags it always brings along
        "implies": {"birds": ["animals"], "coast": ["water"], "lakes-rivers": ["water"], "waterfalls": ["water"]},
        "scene_min": 0.35,  # an analysis scene label counts as a rule suggestion from this score up
        "url": "",  # vision pass; empty = use [captions] url and model
        "model": "",
        "api_key_env": "",  # empty = [captions] api_key_env
        "image_width": 768,
        "max_tokens": 600,
        "extra": {},
        "timeout_s": 120,
    },
    "analyze": {
        "device": "cuda",
        "max_vram_gb": 4.0,  # hard cap; the GPU is shared with other services
        "batch": 8,
        "workers": 6,  # image decode threads
        "size": 1600,  # long side used for analysis
        "person_model": "PekingU/rtdetr_v2_r50vd",
        "animal_model": "google/owlv2-base-patch16-ensemble",
        "clip_model": "openai/clip-vit-large-patch14",
        "person_score": 0.5,
        "animal_score": 0.3,
        "focus_ratio": 0.3,  # region sharpness / sharpest part of the frame to count as in focus
        "person_subject_area": 0.02,  # box area fraction (or height below) to be a subject
        "person_subject_height": 0.25,
        "animal_subject_area": 0.002,
        "face_score": 0.6,  # YuNet confidence
        "person_dominant_area": 0.10,  # a person this big is the subject even when soft
        "person_dominant_height": 0.5,
        "min_face_px": 32,  # a face smaller than this in the full-size original is not recognisable
        "face_to_body": 0.12,  # head height as a share of a standing person's box, to skip tiny people
        "species_extra": {},  # {"Steller's sea eagle" = "bird"}
        "scenes_extra": [],
    },
}

# Tables whose keys are user data rather than settings.
_REPLACE = {"overrides", "wallpapers", "vocabulary", "implies"}
_UPDATE = {"camera_names", "species_extra", "presets", "extra"}

SEARCH = [
    Path("darkroom.toml"),
    Path("~/.config/darkroom/darkroom.toml").expanduser(),
]


class ConfigError(Exception):
    pass


def _merge(base: dict, over: dict, where: str = "") -> None:
    for key, value in over.items():
        if key not in base:
            raise ConfigError(f"unknown config key: {where}{key}")
        if key in _REPLACE:
            base[key] = dict(value)
        elif key in _UPDATE:
            base[key] = {**base[key], **value}
        elif isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{where}{key} must be a table")
            _merge(base[key], value, f"{where}{key}.")
        else:
            base[key] = value


class Config(dict):
    def __init__(self, data: dict, source: Path | None):
        super().__init__(data)
        self.source = source

    def path(self, value: str) -> Path:
        p = Path(os.path.expanduser(value))
        if not p.is_absolute() and self.source is not None:
            p = self.source.parent / p
        return p

    @property
    def state_dir(self) -> Path:
        return self.path(self["paths"]["state"])

    @property
    def db_path(self) -> Path:
        return self.state_dir / "darkroom.db"

    @property
    def out_dir(self) -> Path:
        out = self["paths"]["out"]
        return self.path(out) if out else self.state_dir / "out"

    @property
    def manifest_dir(self) -> Path:
        return self.path(self["site"]["manifest_dir"])

    @property
    def roots(self) -> list[Path]:
        return [self.path(r) for r in self["sources"]["roots"]]

    @property
    def catalogs(self) -> list[Path]:
        from fnmatch import fnmatch

        found: list[Path] = []
        for pattern in self["sources"]["lightroom"]:
            for hit in sorted(glob.glob(str(self.path(pattern)))):
                name = os.path.basename(hit)
                if any(fnmatch(name, x) for x in self["sources"]["lightroom_exclude"]):
                    continue
                found.append(Path(hit))
        return found


def load(path: Path | None = None) -> Config:
    data = copy.deepcopy(DEFAULTS)
    if path is None:
        env = os.environ.get("DARKROOM_CONFIG")
        candidates = [Path(env)] if env else SEARCH
        path = next((p for p in candidates if p.is_file()), None)
    elif not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    if path is not None:
        with open(path, "rb") as fh:
            _merge(data, tomllib.load(fh))
        path = path.resolve()
    return Config(data, path)
