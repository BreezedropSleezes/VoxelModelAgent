"""Magenta key, 1024 fit, and mock concept PNGs that can pass Gate B."""

from __future__ import annotations

from collections import deque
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


def _border_flood_magenta(rgb: np.ndarray, *, tol: float = 48.0) -> np.ndarray | None:
    """Detect uniform magenta (or white-framed magenta) border and flood-fill from canvas edges."""
    h, w = rgb.shape[:2]
    if h < 4 or w < 4:
        return None
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]], axis=0)
    bg = np.median(border, axis=0)

    is_magenta_bg = (
        bg[0] >= 150
        and bg[2] >= 140
        and bg[1] <= 150
        and (bg[0] - bg[1]) >= 40
        and (bg[2] - bg[1]) >= 40
    )
    is_white_frame = bg[0] >= 220 and bg[1] >= 215 and bg[2] >= 205

    if not (is_magenta_bg or is_white_frame):
        return None

    bdist = np.sqrt(np.sum((border - bg) ** 2, axis=-1))
    if float(np.mean(bdist <= tol)) < 0.50:
        return None

    dist = np.sqrt(np.sum((rgb - bg) ** 2, axis=-1))
    magenta_tint = (rgb[..., 0] >= 150) & (rgb[..., 2] >= 140) & (rgb[..., 0] - rgb[..., 1] >= 35) & (rgb[..., 2] - rgb[..., 1] >= 35)
    if is_magenta_bg:
        cand = (dist <= tol) | (magenta_tint & (dist <= tol * 1.5))
    else:
        # Diffusion model drew a white/cream outer frame around a magenta background:
        # flood through the outer frame and any magenta background connected to it.
        cand = (dist <= 36.0) | magenta_tint
    bg_mask = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for x in range(w):
        if cand[0, x] and not bg_mask[0, x]:
            bg_mask[0, x] = True
            q.append((0, x))
        if cand[h - 1, x] and not bg_mask[h - 1, x]:
            bg_mask[h - 1, x] = True
            q.append((h - 1, x))
    for y in range(h):
        if cand[y, 0] and not bg_mask[y, 0]:
            bg_mask[y, 0] = True
            q.append((y, 0))
        if cand[y, w - 1] and not bg_mask[y, w - 1]:
            bg_mask[y, w - 1] = True
            q.append((y, w - 1))
    while q:
        y, x = q.popleft()
        if y > 0 and cand[y - 1, x] and not bg_mask[y - 1, x]:
            bg_mask[y - 1, x] = True
            q.append((y - 1, x))
        if y + 1 < h and cand[y + 1, x] and not bg_mask[y + 1, x]:
            bg_mask[y + 1, x] = True
            q.append((y + 1, x))
        if x > 0 and cand[y, x - 1] and not bg_mask[y, x - 1]:
            bg_mask[y, x - 1] = True
            q.append((y, x - 1))
        if x + 1 < w and cand[y, x + 1] and not bg_mask[y, x + 1]:
            bg_mask[y, x + 1] = True
            q.append((y, x + 1))

    # Also key enclosed interior magenta holes (e.g. inside basket handles or chair legs)
    # that border flood-fill cannot reach, using a strict chroma-key signature + min area.
    mag_samples = rgb[bg_mask & magenta_tint]
    if len(mag_samples) >= 64:
        mag_bg = np.median(mag_samples, axis=0)
        hole_dist = np.sqrt(np.sum((rgb - mag_bg) ** 2, axis=-1))
        strict_mag = (
            (~bg_mask)
            & (hole_dist <= 110.0)
            & (rgb[..., 0] >= 170)
            & (rgb[..., 2] >= 160)
            & ((rgb[..., 0] - rgb[..., 1]) >= 75)
            & ((rgb[..., 2] - rgb[..., 1]) >= 65)
            & (np.abs(rgb[..., 0] - rgb[..., 2]) <= 55)
        )
        if np.any(strict_mag):
            visited = np.zeros((h, w), dtype=bool)
            ys, xs = np.nonzero(strict_mag)
            for sy, sx in zip(ys.tolist(), xs.tolist()):
                if visited[sy, sx]:
                    continue
                comp: list[tuple[int, int]] = []
                hq: deque[tuple[int, int]] = deque([(sy, sx)])
                visited[sy, sx] = True
                while hq:
                    cy, cx = hq.popleft()
                    comp.append((cy, cx))
                    if cy > 0 and strict_mag[cy - 1, cx] and not visited[cy - 1, cx]:
                        visited[cy - 1, cx] = True
                        hq.append((cy - 1, cx))
                    if cy + 1 < h and strict_mag[cy + 1, cx] and not visited[cy + 1, cx]:
                        visited[cy + 1, cx] = True
                        hq.append((cy + 1, cx))
                    if cx > 0 and strict_mag[cy, cx - 1] and not visited[cy, cx - 1]:
                        visited[cy, cx - 1] = True
                        hq.append((cy, cx - 1))
                    if cx + 1 < w and strict_mag[cy, cx + 1] and not visited[cy, cx + 1]:
                        visited[cy, cx + 1] = True
                        hq.append((cy, cx + 1))
                if len(comp) >= 16:
                    for cy, cx in comp:
                        bg_mask[cy, cx] = True
    return bg_mask


def key_magenta(im: Image.Image, key: tuple[int, int, int] = MAGENTA, tol: int = KEY_TOL) -> Image.Image:
    arr = np.array(im.convert("RGBA"))
    rgb = arr[..., :3].astype(np.int16)
    hit = (
        (np.abs(rgb[..., 0] - key[0]) <= tol)
        & (np.abs(rgb[..., 1] - key[1]) <= tol)
        & (np.abs(rgb[..., 2] - key[2]) <= tol)
    )
    if key == MAGENTA:
        flood = _border_flood_magenta(rgb)
        if flood is not None:
            hit = hit | flood
    arr[hit, 3] = 0
    # 2 px de-magenta / strip magenta halo on the remaining fringe
    if np.any(hit):
        ring1 = (
            np.roll(hit, 1, 0) | np.roll(hit, -1, 0) | np.roll(hit, 1, 1) | np.roll(hit, -1, 1)
        ) & (~hit)
        ring2 = (
            np.roll(ring1, 1, 0) | np.roll(ring1, -1, 0) | np.roll(ring1, 1, 1) | np.roll(ring1, -1, 1)
        ) & (~hit) & (~ring1)
        fringe = ring1 | ring2
        # Drop residual magenta/pink halo pixels right next to keyed background
        if key == MAGENTA:
            r_ch = arr[..., 0].astype(np.int16)
            g_ch = arr[..., 1].astype(np.int16)
            b_ch = arr[..., 2].astype(np.int16)
            halo = fringe & ((r_ch - g_ch) >= 28) & ((b_ch - g_ch) >= 28) & (r_ch >= 140) & (b_ch >= 130)
            arr[halo, 3] = 0
            ring1 = ring1 & (~halo)
        for c, kv in enumerate(key):
            channel = arr[..., c].astype(np.int16)
            channel[ring1] = np.clip(channel[ring1] + (128 - kv) // 4, 0, 255)
            arr[ring1, c] = channel[ring1].astype(np.uint8)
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
