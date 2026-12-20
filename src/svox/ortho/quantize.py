"""Lock three views onto one palette extracted from the frozen front."""

from __future__ import annotations

import numpy as np
from PIL import Image

from svox.views import _occupied


def quantize_to_palette(im: Image.Image, palette: list[tuple[int, int, int]]) -> Image.Image:
    arr = np.array(im.convert("RGBA"))
    if not palette:
        return Image.fromarray(arr)
    occ = _occupied(arr)
    if not np.any(occ):
        return Image.fromarray(arr)
    pal = np.asarray(palette, dtype=np.int16)
    pix = arr[occ, :3].astype(np.int16)
    # L2 to palette
    d = ((pix[:, None, :] - pal[None, :, :]) ** 2).sum(axis=2)
    idx = np.argmin(d, axis=1)
    arr[occ, :3] = pal[idx].astype(np.uint8)
    return Image.fromarray(arr)


def palette_from_front(im: Image.Image, max_colors: int = 16) -> list[tuple[int, int, int]]:
    from svox.stylize.wu import wu_palette

    arr = np.asarray(im.convert("RGBA"))
    occ = _occupied(arr)
    if not np.any(occ):
        return [(128, 128, 128)]
    return wu_palette(arr[occ][:, :3], max_colors)
