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


CODE_LABELS: dict[str, str] = {
    "EMPTY": "画布空白",
    "SUBJECT_TOO_SMALL": "主体过小",
    "SUBJECT_TOO_LARGE": "主体过大",
    "CROPPED": "边缘被裁切",
    "BUSY_BG": "背景不纯",
    "MULTI_OBJECT": "多物体/分离块",
    "TINY_NOISE": "散点噪点过多",
    "PALETTE_OVERFLOW": "颜色过多",
    "HIGH_FREQ": "高频纹理过密",
    "PHOTO_OR_SCREENSHOT": "疑似照片/截图",
    "TEXT": "画面含文字",
    "WRONG_OBJECT": "主体与描述不符",
    "IS_SHEET": "疑似多图拼版",
    "BUILDING": "疑似建筑/房屋",
    "PALETTE_WIDE": "色数偏多",
    "RENDER_LIKE": "偏渲染质感",
}


def explain_codes(codes: list[str] | None, metrics: dict[str, Any] | None = None) -> list[str]:
    """Return human-readable Chinese explanations for Gate B codes."""
    m = metrics or {}
    out: list[str] = []
    for code in codes or []:
        if code == "SUBJECT_TOO_SMALL" and "fg_coverage" in m:
            out.append(f"主体过小(占比 {m['fg_coverage'] * 100:.0f}%，需 18%–80%)")
        elif code == "SUBJECT_TOO_LARGE" and "fg_coverage" in m:
            out.append(f"主体过大(占比 {m['fg_coverage'] * 100:.0f}%，需 18%–80%)")
        elif code == "BUSY_BG" and "border_transparent" in m:
            out.append(f"背景不纯(边缘透明 {m['border_transparent'] * 100:.0f}%，需 ≥98%)")
        elif code == "MULTI_OBJECT" and "largest_component_ratio" in m:
            out.append(f"多物体分离(最大块 {m['largest_component_ratio'] * 100:.0f}%，需 ≥85%)")
        elif code == "TINY_NOISE" and "speckle_count" in m:
            out.append(f"噪点过多({int(m['speckle_count'])} 处，需 ≤12)")
        elif code == "PALETTE_OVERFLOW" and "palette_count" in m:
            out.append(f"颜色过多({int(m['palette_count'])} 色，需 ≤28)")
        elif code == "HIGH_FREQ" and "hf_variance" in m:
            out.append(f"高频纹理过密({m['hf_variance']:.0f}，需 ≤1200)")
        else:
            out.append(CODE_LABELS.get(code, code))
    return out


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


def _merged_palette_count(pixels: np.ndarray, *, min_ratio: float = 0.003) -> int:
    if pixels.size == 0:
        return 0
    # Bucket into 8-step RGB bins so 1-px anti-aliasing/compression fringes merge cleanly
    quant = (pixels.reshape(-1, 3) // 8) * 8 + 4
    uniq, counts = np.unique(quant, axis=0, return_counts=True)
    if len(uniq) <= 1:
        return int(len(uniq))
    order = np.argsort(-counts)
    uniq = uniq[order]
    counts = counts[order]
    total = int(counts.sum())
    used = np.zeros(len(uniq), dtype=bool)
    groups = 0
    for i, color in enumerate(uniq):
        if used[i]:
            continue
        de = delta_e76(uniq, np.broadcast_to(color, uniq.shape))
        hit = (~used) & (de < 12)
        used |= hit
        if int(counts[hit].sum()) / max(total, 1) >= min_ratio:
            groups += 1
    return max(groups, 1)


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
    elif coverage > 0.80:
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
    # Ignore 1-2px keying fringe flecks (<= 8 px); only count visible detached speckles
    tiny = sum(1 for s in sizes if 8 < s < max(9, 0.002 * fg_n))
    if tiny > 12:
        codes.append("TINY_NOISE")

    palette_count = _merged_palette_count(arr[fg][:, :3]) if fg_n else 0
    if palette_count > 28:
        codes.append("PALETTE_OVERFLOW")

    hf = 0.0
    if fg_n:
        # Erode 2 px inward so silhouette-to-background edge jumps aren't miscounted as interior texture noise
        inner = fg.copy()
        for _ in range(2):
            inner = (
                inner
                & np.roll(inner, 1, 0)
                & np.roll(inner, -1, 0)
                & np.roll(inner, 1, 1)
                & np.roll(inner, -1, 1)
            )
        hf_mask = inner if np.any(inner) else fg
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
        hf = float(np.var(lap[hf_mask]))
        if hf > 1200:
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
