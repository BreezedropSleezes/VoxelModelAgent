"""Gray pad for mesh APIs, nearest-neighbor shrink, alpha checks."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

GRAY = (128, 128, 128)
MAX_AXIS = 64


def encode_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def decode_rgba(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im.convert("RGBA")


def pad_gray(im: Image.Image, fill: tuple[int, int, int] = GRAY) -> Image.Image:
    """Opaque gray where alpha is empty or keyed magenta. Mesh APIs want a simple ground."""
    arr = np.array(im.convert("RGBA"))
    rgb = arr[..., :3].astype(np.int16)
    magenta = (
        (np.abs(rgb[..., 0] - 255) <= 8)
        & (np.abs(rgb[..., 1] - 0) <= 8)
        & (np.abs(rgb[..., 2] - 255) <= 8)
    )
    empty = (arr[..., 3] < 16) | magenta
    arr[empty, 0] = fill[0]
    arr[empty, 1] = fill[1]
    arr[empty, 2] = fill[2]
    arr[empty, 3] = 255
    return Image.fromarray(arr)


def concept_alpha_ok(im: Image.Image) -> bool:
    arr = np.asarray(im.convert("RGBA"))
    fg = arr[..., 3] >= 16
    if not np.any(fg):
        return False
    h, w = fg.shape
    ring = np.zeros_like(fg)
    m = min(8, h // 8, w // 8)
    if m <= 0:
        return True
    ring[:m, :] = True
    ring[-m:, :] = True
    ring[:, :m] = True
    ring[:, -m:] = True
    ring_n = int(np.count_nonzero(ring))
    clear = 1.0 - int(np.count_nonzero(fg & ring)) / max(ring_n, 1)
    cov = int(np.count_nonzero(fg)) / max(h * w, 1)
    return clear >= 0.98 and 0.05 <= cov <= 0.85


def downscale_nn(im: Image.Image, max_axis: int = MAX_AXIS) -> Image.Image:
    """Uniform nearest-neighbor. Never stretch. Never upscale."""
    im = im.convert("RGBA")
    w, h = im.size
    if w <= 0 or h <= 0:
        return im
    longest = max(w, h)
    if longest <= max_axis:
        return im
    scale = max_axis / longest
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return im.resize((nw, nh), Image.Resampling.NEAREST)
