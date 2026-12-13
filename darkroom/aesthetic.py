"""Aesthetic score from the stored CLIP ViT-L/14 image embeddings.

Uses the LAION improved-aesthetic-predictor head (Apache-2.0), collapsed to one affine map
(see scripts/collapse_aesthetic.py). The score is roughly a 1-10 rating; on a typical archive
most photos land between 4.5 and 6.5. It is a ranking aid within an album, not a verdict.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files

import numpy as np

MODEL = "openai/clip-vit-large-patch14"


@cache
def _head() -> tuple[np.ndarray, float]:
    m = json.loads(files("darkroom").joinpath("data/aesthetic_l14.json").read_text())
    return np.asarray(m["w"], dtype=np.float32), float(m["bias"])


def embeddings(con, ids=None) -> tuple[list[int], np.ndarray]:
    """(photo ids, L2-normalised float32 matrix) for embeddings made with the supported CLIP model."""
    rows = con.execute("SELECT photo_id, vec FROM embeddings WHERE model = ?", (MODEL,)).fetchall()
    if ids is not None:
        ids = set(ids)
        rows = [r for r in rows if r[0] in ids]
    if not rows:
        return [], np.zeros((0, 768), dtype=np.float32)
    X = np.stack([np.frombuffer(r[1], dtype=np.float16) for r in rows]).astype(np.float32)
    X /= np.linalg.norm(X, axis=1, keepdims=True)
    return [r[0] for r in rows], X


def score_matrix(X: np.ndarray) -> np.ndarray:
    w, b = _head()
    return X @ w + b


def scores(con) -> dict[int, float]:
    """photo id -> aesthetic score, for every photo with a supported embedding (milliseconds for 10k)."""
    ids, X = embeddings(con)
    return {i: round(float(v), 3) for i, v in zip(ids, score_matrix(X))}
