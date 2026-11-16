"""Xiaolin Wu (1992) color quantization on a 32³ histogram, plus rare-slot rescue."""

from __future__ import annotations

import numpy as np

BOX = 33  # prefix cube 0..32; histogram lives in 1..32


def rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """sRGB uint8 (..., 3) → Lab."""
    s = rgb.astype(np.float64) / 255.0
    a = s <= 0.04045
    lin = np.empty_like(s)
    lin[a] = s[a] / 12.92
    lin[~a] = ((s[~a] + 0.055) / 1.055) ** 2.4
    m = np.array(
        [
            [0.4124564, 0.3575761, 0.1804375],
            [0.2126729, 0.7151522, 0.0721750],
            [0.0193339, 0.1191920, 0.9503041],
        ]
    )
    xyz = lin @ m.T
    xyz /= np.array([0.95047, 1.0, 1.08883])
    e = 216 / 24389
    k = 24389 / 27
    f = np.empty_like(xyz)
    big = xyz > e
    f[big] = np.cbrt(xyz[big])
    f[~big] = (k * xyz[~big] + 16.0) / 116.0
    lab = np.empty_like(xyz)
    lab[..., 0] = 116.0 * f[..., 1] - 16.0
    lab[..., 1] = 500.0 * (f[..., 0] - f[..., 1])
    lab[..., 2] = 200.0 * (f[..., 1] - f[..., 2])
    return lab


def delta_e76(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    d = rgb_to_lab(a) - rgb_to_lab(b)
    return np.sqrt(np.sum(d * d, axis=-1))


def _prefix(cube: np.ndarray) -> np.ndarray:
    return cube.cumsum(0).cumsum(1).cumsum(2)


def _sum_box(prefix: np.ndarray, r0: int, r1: int, g0: int, g1: int, b0: int, b1: int) -> float:
    """Inclusive histogram cells r0..r1, g0..g1, b0..b1 (1..32)."""

    def v(r: int, g: int, b: int) -> float:
        if r < 0 or g < 0 or b < 0:
            return 0.0
        return float(prefix[r, g, b])

    return (
        v(r1, g1, b1)
        - v(r0 - 1, g1, b1)
        - v(r1, g0 - 1, b1)
        - v(r1, g1, b0 - 1)
        + v(r0 - 1, g0 - 1, b1)
        + v(r0 - 1, g1, b0 - 1)
        + v(r1, g0 - 1, b0 - 1)
        - v(r0 - 1, g0 - 1, b0 - 1)
    )


def wu_palette(pixels: np.ndarray, k: int) -> list[tuple[int, int, int]]:
    """pixels (n, 3) uint8. Returns up to k RGB centers."""
    k = max(1, int(k))
    if pixels.size == 0:
        return [(128, 128, 128)]
    pix = np.asarray(pixels, dtype=np.uint8).reshape(-1, 3)
    uniq, counts = np.unique(pix, axis=0, return_counts=True)
    if len(uniq) <= k:
        order = np.argsort(-counts)
        return [tuple(int(c) for c in row) for row in uniq[order]]

    wt = np.zeros((BOX, BOX, BOX), dtype=np.float64)
    mr = np.zeros_like(wt)
    mg = np.zeros_like(wt)
    mb = np.zeros_like(wt)
    m2 = np.zeros_like(wt)
    ri = (uniq[:, 0] >> 3) + 1
    gi = (uniq[:, 1] >> 3) + 1
    bi = (uniq[:, 2] >> 3) + 1
    for r, g, b, n, (rr, gg, bb) in zip(ri, gi, bi, counts, uniq):
        wt[r, g, b] += n
        mr[r, g, b] += n * int(rr)
        mg[r, g, b] += n * int(gg)
        mb[r, g, b] += n * int(bb)
        m2[r, g, b] += n * (int(rr) ** 2 + int(gg) ** 2 + int(bb) ** 2)

    pwt, pmr, pmg, pmb, pm2 = map(_prefix, (wt, mr, mg, mb, m2))
    boxes = [(1, 32, 1, 32, 1, 32)]
    while len(boxes) < k:
        best_i = -1
        best_cut = None
        best_gain = -1.0
        for i, box in enumerate(boxes):
            cut, gain = _best_cut(pwt, pmr, pmg, pmb, pm2, box)
            if cut is not None and gain > best_gain:
                best_gain = gain
                best_cut = cut
                best_i = i
        if best_i < 0 or best_cut is None:
            break
        boxes.pop(best_i)
        boxes.extend(best_cut)

    palette: list[tuple[int, int, int]] = []
    for box in boxes:
        w = _sum_box(pwt, *box)
        if w <= 0:
            continue
        r = int(round(_sum_box(pmr, *box) / w))
        g = int(round(_sum_box(pmg, *box) / w))
        b = int(round(_sum_box(pmb, *box) / w))
        palette.append((max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
    return palette[:k] or [(128, 128, 128)]


def _box_var(pwt, pmr, pmg, pmb, pm2, box) -> float:
    w = _sum_box(pwt, *box)
    if w <= 0:
        return 0.0
    m2 = _sum_box(pm2, *box)
    sr = _sum_box(pmr, *box)
    sg = _sum_box(pmg, *box)
    sb = _sum_box(pmb, *box)
    return m2 - (sr * sr + sg * sg + sb * sb) / w


def _best_cut(pwt, pmr, pmg, pmb, pm2, box):
    r0, r1, g0, g1, b0, b1 = box
    w = _sum_box(pwt, r0, r1, g0, g1, b0, b1)
    if w <= 1:
        return None, -1.0
    parent = _box_var(pwt, pmr, pmg, pmb, pm2, box)
    best_pair = None
    best_gain = -1.0

    def consider(a, b) -> None:
        nonlocal best_pair, best_gain
        wa = _sum_box(pwt, *a)
        wb = _sum_box(pwt, *b)
        if wa < 1 or wb < 1:
            return
        gain = parent - _box_var(pwt, pmr, pmg, pmb, pm2, a) - _box_var(pwt, pmr, pmg, pmb, pm2, b)
        if gain > best_gain:
            best_gain = gain
            best_pair = (a, b)

    for cut in range(r0, r1):
        consider((r0, cut, g0, g1, b0, b1), (cut + 1, r1, g0, g1, b0, b1))
    for cut in range(g0, g1):
        consider((r0, r1, g0, cut, b0, b1), (r0, r1, cut + 1, g1, b0, b1))
    for cut in range(b0, b1):
        consider((r0, r1, g0, g1, b0, cut), (r0, r1, g0, g1, cut + 1, b1))
    return best_pair, best_gain


def rare_slots(
    pixels: np.ndarray,
    palette: list[tuple[int, int, int]],
    *,
    max_extra: int = 2,
    min_ratio: float = 0.01,
    min_de: float = 20.0,
) -> list[tuple[int, int, int]]:
    """Replace the smallest clusters with up to two rare-but-distinct colors."""
    if pixels.size == 0 or not palette:
        return palette
    pix = np.asarray(pixels, dtype=np.uint8).reshape(-1, 3)
    n = len(pix)
    uniq, counts = np.unique(pix, axis=0, return_counts=True)
    pal = np.asarray(palette, dtype=np.uint8)
    used = {tuple(int(c) for c in row) for row in pal}
    extra: list[tuple[int, int, int]] = []
    for idx in np.argsort(-counts):
        if len(extra) >= max_extra:
            break
        if counts[idx] / n < min_ratio:
            continue
        color = tuple(int(c) for c in uniq[idx])
        if color in used:
            continue
        de = float(np.min(delta_e76(uniq[idx][None, :], pal)))
        if de <= min_de:
            continue
        extra.append(color)
        used.add(color)
    if not extra:
        return palette
    dists = np.stack(
        [np.sum((pix.astype(np.int16) - np.asarray(c, dtype=np.int16)) ** 2, axis=1) for c in palette]
    )
    assigned = np.argmin(dists, axis=0)
    sizes = [int(np.sum(assigned == i)) for i in range(len(palette))]
    order = np.argsort(sizes)
    out = list(palette)
    for i, color in enumerate(extra):
        out[int(order[i])] = color
    return out
