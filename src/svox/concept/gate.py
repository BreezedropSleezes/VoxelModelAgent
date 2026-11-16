"""Deterministic Gate B metrics on keyed RGBA."""

from __future__ import annotations

from collections import deque
from typing import Any

import numpy as np
from PIL import Image

from svox.stylize.wu import delta_e76

HARD_CODES = frozenset(
    {
        "EMPTY",
        "SUBJECT_TOO_SMALL",
        "SUBJECT_TOO_LARGE",
        "CROPPED",
        "BUSY_BG",
        "MULTI_OBJECT",
        "TINY_NOISE",
        "PALETTE_OVERFLOW",
        "HIGH_FREQ",
        "PHOTO_OR_SCREENSHOT",
        "TEXT",
        "WRONG_OBJECT",
        "IS_SHEET",
        "BUILDING",
    }
)


def _fg(arr: np.ndarray) -> np.ndarray:
    return arr[..., 3] >= 16


def _component_sizes(mask: np.ndarray) -> list[int]:
    h, w = mask.shape
    seen = np.zeros((h, w), dtype=bool)
    sizes: list[int] = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if seen[y0, x0]:
            continue
        q = deque([(y0, x0)])
        seen[y0, x0] = True
        n = 0
        while q:
            y, x = q.popleft()
            n += 1
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    q.append((ny, nx))
        sizes.append(n)
    return sizes


def _merged_palette_count(pixels: np.ndarray) -> int:
    if pixels.size == 0:
        return 0
    uniq = np.unique(pixels.reshape(-1, 3), axis=0)
    if len(uniq) <= 1:
        return int(len(uniq))
    used = np.zeros(len(uniq), dtype=bool)
    groups = 0
    for i, color in enumerate(uniq):
        if used[i]:
            continue
        de = delta_e76(uniq, np.broadcast_to(color, uniq.shape))
        used |= de < 12
        groups += 1
    return groups


def score_candidate(im: Image.Image, *, describe: dict[str, Any] | None = None, subject: str = "") -> dict[str, Any]:
    arr = np.asarray(im.convert("RGBA"))
    fg = _fg(arr)
    h, w = fg.shape
    total = h * w
    fg_n = int(np.count_nonzero(fg))
    coverage = fg_n / max(total, 1)
    codes: list[str] = []
    if coverage < 0.01:
        codes.append("EMPTY")
    elif coverage < 0.18:
        codes.append("SUBJECT_TOO_SMALL")
    elif coverage > 0.62:
        codes.append("SUBJECT_TOO_LARGE")

    if fg_n:
        ys, xs = np.nonzero(fg)
        if int(ys.min()) < 8 or int(xs.min()) < 8 or int(ys.max()) >= h - 8 or int(xs.max()) >= w - 8:
            codes.append("CROPPED")

    ring = np.zeros_like(fg)
    ring[:8, :] = True
    ring[-8:, :] = True
    ring[:, :8] = True
    ring[:, -8:] = True
    ring_n = int(np.count_nonzero(ring))
    ring_clear = 1.0 - (int(np.count_nonzero(fg & ring)) / max(ring_n, 1))
    if ring_clear < 0.98:
        codes.append("BUSY_BG")

    sizes = _component_sizes(fg) if fg_n else []
    largest = max(sizes) if sizes else 0
    largest_ratio = largest / max(fg_n, 1)
    if fg_n and largest_ratio < 0.85:
        codes.append("MULTI_OBJECT")
    tiny = sum(1 for s in sizes if s < max(1, 0.002 * fg_n))
    if tiny > 6:
        codes.append("TINY_NOISE")

    palette_count = _merged_palette_count(arr[fg][:, :3]) if fg_n else 0
    if palette_count > 16:
        codes.append("PALETTE_OVERFLOW")

    hf = 0.0
    if fg_n:
        lum = (
            0.299 * arr[..., 0].astype(np.float32)
            + 0.587 * arr[..., 1].astype(np.float32)
            + 0.114 * arr[..., 2].astype(np.float32)
        )
        lap = (
            -4 * lum
            + np.roll(lum, 1, 0)
            + np.roll(lum, -1, 0)
            + np.roll(lum, 1, 1)
            + np.roll(lum, -1, 1)
        )
        hf = float(np.var(lap[fg]))
        if hf > 120:
            codes.append("HIGH_FREQ")

    flags = list((describe or {}).get("flags") or [])
    if "photo" in flags or "screenshot" in flags:
        codes.append("PHOTO_OR_SCREENSHOT")
    if "text" in flags:
        codes.append("TEXT")
    if "building" in flags:
        codes.append("BUILDING")
    viewpoint = str((describe or {}).get("viewpoint") or "")
    if "sheet" in flags or "sprite" in viewpoint or "orthographic" in viewpoint:
        codes.append("IS_SHEET")
    obj = str((describe or {}).get("object") or "")
    if subject and obj and subject.lower() not in obj.lower() and obj.lower() not in subject.lower():
        # allow zh/en mismatch when describe is empty-ish
        if obj not in {"", "object", "prop"}:
            codes.append("WRONG_OBJECT")

    hard = [c for c in codes if c in HARD_CODES]
    soft = []
    if 9 <= palette_count <= 16 and "PALETTE_OVERFLOW" not in hard:
        soft.append("PALETTE_WIDE")
    if "render" in flags:
        soft.append("RENDER_LIKE")

    hard_pass = not hard
    score = 0.0
    if hard_pass:
        score = 100.0 - 8 * (palette_count - 6) - hf / 10.0
    return {
        "hard_pass": hard_pass,
        "codes": hard + soft,
        "metrics": {
            "fg_coverage": coverage,
            "border_transparent": ring_clear,
            "palette_count": palette_count,
            "speckle_count": tiny,
            "largest_component_ratio": largest_ratio,
            "hf_variance": hf,
        },
        "score": score,
    }
