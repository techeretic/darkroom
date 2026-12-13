"""Contact sheets: a grid of thumbnails with a caption under each, written as one JPEG."""

from __future__ import annotations

from pathlib import Path


def contact_sheet(items: list[tuple[Path, str]], out: Path, thumb: int = 360, cols: int = 6,
                  title: str | None = None) -> Path:
    """items: (source image, caption). Captions are plain text, one or two short lines."""
    import pyvips

    cells = []
    for src, caption in items:
        try:
            im = pyvips.Image.thumbnail(str(src), thumb, height=thumb, size="down")
            if im.bands == 1:
                im = im.colourspace("srgb")
            im = im.extract_band(0, n=3) if im.bands > 3 else im
        except pyvips.Error:
            im = pyvips.Image.black(thumb, thumb, bands=3) + 60
        im = im.gravity("centre", thumb, thumb, extend="background", background=[24, 24, 24])
        text = pyvips.Image.text(_escape(caption), width=thumb - 8, height=40, font="sans 11", rgba=False)
        label = text.gravity("north-west", thumb, 44, extend="black").linear(0.9, 0).cast("uchar")
        label = label.bandjoin([label, label]) if label.bands == 1 else label
        cells.append(im.cast("uchar").join(label, "vertical").embed(6, 6, thumb + 12, thumb + 56,
                                                                    extend="background", background=[12, 12, 12]))
    if not cells:
        raise ValueError("nothing to draw")
    grid = pyvips.Image.arrayjoin(cells, across=min(cols, len(cells)), background=[12, 12, 12])
    if title:
        head = pyvips.Image.text(_escape(title), width=grid.width - 24, height=40, font="sans bold 16")
        head = head.gravity("west", grid.width, 52, extend="black").cast("uchar")
        grid = head.bandjoin([head, head]).join(grid, "vertical")
    out.parent.mkdir(parents=True, exist_ok=True)
    grid.write_to_file(str(out), Q=82)
    return out


def _escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
