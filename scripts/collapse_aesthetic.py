"""Collapse the LAION improved-aesthetic-predictor head into one weight vector.

The head (sac+logos+ava1-l14-linearMSE.pth, Apache-2.0, by Christoph Schuhmann and LAION,
https://github.com/christophschuhmann/improved-aesthetic-predictor) is five Linear layers with
dropout and no activations, so at inference it is a single affine map: score = w . x + b, where x
is the L2-normalised CLIP ViT-L/14 image embedding. This script reproduces the bundled
darkroom/data/aesthetic_l14.json from the original weights:

    curl -LO https://github.com/christophschuhmann/improved-aesthetic-predictor/raw/main/sac+logos+ava1-l14-linearMSE.pth
    uv run --extra analyze python scripts/collapse_aesthetic.py sac+logos+ava1-l14-linearMSE.pth
"""

import hashlib
import json
import sys
from pathlib import Path

import torch

SHA256 = "21dd590f3ccdc646f0d53120778b296013b096a035a2718c9cb0d511bff0f1e0"

src = Path(sys.argv[1])
digest = hashlib.sha256(src.read_bytes()).hexdigest()
if digest != SHA256:
    sys.exit(f"unexpected checksum {digest}")
sd = torch.load(src, map_location="cpu", weights_only=True)
layers = sorted({k.rsplit(".", 1)[0] for k in sd}, key=lambda k: int(k.split(".")[1]))
W = torch.eye(768, dtype=torch.float64)
b = torch.zeros(768, dtype=torch.float64)
for name in layers:  # x -> A x + c, composed in order
    A, c = sd[f"{name}.weight"].double(), sd[f"{name}.bias"].double()
    W, b = A @ W, A @ b + c
w = W[0]
# Check against the layer-by-layer forward pass on random unit vectors.
x = torch.nn.functional.normalize(torch.randn(64, 768, dtype=torch.float64), dim=-1)
y = x
for name in layers:
    y = y @ sd[f"{name}.weight"].double().T + sd[f"{name}.bias"].double()
assert torch.allclose(x @ w + b[0], y[:, 0], atol=1e-9)
out = Path(__file__).resolve().parents[1] / "darkroom" / "data" / "aesthetic_l14.json"
out.write_text(json.dumps({
    "source": "https://github.com/christophschuhmann/improved-aesthetic-predictor",
    "weights": "sac+logos+ava1-l14-linearMSE.pth",
    "sha256": SHA256,
    "license": "Apache-2.0",
    "clip_model": "openai/clip-vit-large-patch14",
    "bias": float(b[0]),
    "w": [round(float(v), 9) for v in w],
}) + "\n")
print(f"wrote {out} ({len(layers)} layers collapsed, bias {float(b[0]):.4f})")
