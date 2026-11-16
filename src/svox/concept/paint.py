"""Magenta key, 1024 fit, and mock concept PNGs that can pass Gate B."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageDraw

MAGENTA = (255, 0, 255)
KEY_TOL = 8
SIZE = 1024


def encode_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def decode_rgba(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im.convert("RGBA")


def fit_square(im: Image.Image, size: int = SIZE, fill: tuple[int, int, int] = MAGENTA) -> Image.Image:
    """Uniform scale into size×size; pad with key color. Never stretch."""
    im = im.convert("RGBA")
    w, h = im.size
    canvas = Image.new("RGBA", (size, size), fill + (255,))
    if w <= 0 or h <= 0:
        return canvas
    scale = min(size / w, size / h)
    nw = max(1, min(size, int(round(w * scale))))
    nh = max(1, min(size, int(round(h * scale))))
    resample = Image.Resampling.BOX if scale < 0.999 else Image.Resampling.NEAREST
    fitted = im.resize((nw, nh), resample)
    x0 = (size - nw) // 2
    y0 = (size - nh) // 2
    canvas.paste(fitted, (x0, y0), fitted)
    return canvas


def key_magenta(im: Image.Image, key: tuple[int, int, int] = MAGENTA, tol: int = KEY_TOL) -> Image.Image:
    arr = np.array(im.convert("RGBA"))
    rgb = arr[..., :3].astype(np.int16)
    hit = (
        (np.abs(rgb[..., 0] - key[0]) <= tol)
        & (np.abs(rgb[..., 1] - key[1]) <= tol)
        & (np.abs(rgb[..., 2] - key[2]) <= tol)
    )
    arr[hit, 3] = 0
    # 1 px de-magenta on the remaining fringe
    if np.any(hit):
        neighbor = (
            np.roll(hit, 1, 0) | np.roll(hit, -1, 0) | np.roll(hit, 1, 1) | np.roll(hit, -1, 1)
        ) & (~hit)
        for c, kv in enumerate(key):
            channel = arr[..., c].astype(np.int16)
            channel[neighbor] = np.clip(channel[neighbor] + (128 - kv) // 4, 0, 255)
            arr[neighbor, c] = channel[neighbor].astype(np.uint8)
    return Image.fromarray(arr)


def mock_concept_png(seed: int, *, subject: str = "carrot") -> bytes:
    """1024² magenta field + a chunky centered prop. Coverage ~0.3, not cropped."""
    rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)
    im = Image.new("RGBA", (SIZE, SIZE), MAGENTA + (255,))
    draw = ImageDraw.Draw(im)
    jitter = int(rng.integers(-18, 19))
    cx, cy = SIZE // 2 + jitter, SIZE // 2 + 20
    if "carrot" in subject.lower() or "胡萝卜" in subject:
        root = (224, 122, 47, 255)
        shade = (196, 92, 26, 255)
        leaf = (62, 122, 58, 255)
        leaf_d = (47, 90, 40, 255)
        draw.ellipse((cx - 280, cy - 20, cx + 280, cy + 360), fill=root)
        draw.ellipse((cx - 180, cy + 80, cx + 180, cy + 320), fill=shade)
        for i, dx in enumerate((-110, 0, 110)):
            color = leaf if i != 1 else leaf_d
            draw.rectangle((cx + dx - 48, cy - 300, cx + dx + 48, cy + 10), fill=color)
    else:
        body = (180, 120, 70, 255)
        draw.rounded_rectangle((cx - 240, cy - 240, cx + 240, cy + 240), radius=48, fill=body)
        draw.rectangle((cx - 80, cy - 80, cx + 80, cy + 80), fill=(90, 90, 95, 255))
    return encode_png(im)
