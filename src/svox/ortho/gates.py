"""Deterministic ViewSet gates. No model calls."""

from __future__ import annotations

from typing import Any

import numpy as np

from svox.views import ViewMaps, carve_visual_hull, silhouette_iou


def _kl(p: np.ndarray, q: np.ndarray) -> float:
    m = (p > 0) & (q > 0)
    if not np.any(m):
        return 0.0
    return float(np.sum(p[m] * np.log(p[m] / q[m])))


def _hist(rgb: np.ndarray, bins: int = 6) -> np.ndarray:
    if rgb.size == 0:
        return np.ones(bins**3, dtype=np.float64) / (bins**3)
    q = np.clip((rgb.astype(np.int32) * bins) // 256, 0, bins - 1)
    idx = q[:, 0] * bins * bins + q[:, 1] * bins + q[:, 2]
    h = np.bincount(idx, minlength=bins**3).astype(np.float64)
    s = h.sum()
    h = h / s if s else h
    return h + 1e-12


def _js(p: np.ndarray, q: np.ndarray) -> float:
    m = 0.5 * (p + q)
    return 0.5 * _kl(p, m) + 0.5 * _kl(q, m)


def _support_ok(a: np.ndarray, b: np.ndarray) -> bool:
    if a.shape != b.shape:
        return False
    if np.array_equal(a, b):
        return True
    da = a | np.roll(a, 1) | np.roll(a, -1)
    db = b | np.roll(b, 1) | np.roll(b, -1)
    return bool(np.all(a <= db) and np.all(b <= da))


def score_viewset(maps: ViewMaps, *, source: str = "uploaded") -> dict[str, Any]:
    failures: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}
    sx, sy, sz = maps.size
    metrics["voxel_size"] = [int(sx), int(sy), int(sz)]

    names = {
        "front": maps.front_occ,
        "side": maps.side_occ,
        "top": maps.top_occ,
    }
    for name, occ in names.items():
        n = int(np.count_nonzero(occ))
        metrics[f"{name}_fg"] = n
        if n == 0:
            failures.append(f"EMPTY_{name.upper()}")

    longest = max(sx, sy, sz)
    if longest > 64:
        failures.append("AXIS_CAP")

    # Flush / cropped: only on working-size images, not already-tiny carving grids.
    if longest > 24:
        for name, occ in names.items():
            if not np.any(occ):
                continue
            axes = occ.nonzero()
            flush = (
                int(axes[0].min()) == 0
                and int(axes[0].max()) == occ.shape[0] - 1
                and int(axes[1].min()) == 0
                and int(axes[1].max()) == occ.shape[1] - 1
            )
            if flush:
                warnings.append(f"FLUSH_{name.upper()}")

    front_y = maps.front_occ.any(axis=0)
    side_y = maps.side_occ.any(axis=0)
    if not _support_ok(front_y, side_y):
        failures.append("SUPPORT_Y")
    front_x = maps.front_occ.any(axis=1)
    top_x = maps.top_occ.any(axis=1)
    if not _support_ok(front_x, top_x):
        failures.append("SUPPORT_X")
    side_z = maps.side_occ.any(axis=1)
    top_z = maps.top_occ.any(axis=0)
    if not _support_ok(side_z, top_z):
        failures.append("SUPPORT_Z")

    if all(np.any(o) for o in names.values()):
        vol = carve_visual_hull(maps)
        iou = silhouette_iou(vol, maps)
        metrics["hull_iou"] = iou
        metrics["filled"] = int(vol.count_filled())
        if iou < 0.70:
            failures.append("HULL_IOU")
        elif iou < 0.85:
            warnings.append("HULL_IOU")
        if vol.count_filled() <= 0:
            failures.append("EMPTY_HULL")

    if sz <= 2 and sx > 8 and sy > 8:
        failures.append("FLAT")
        metrics["thickness"] = int(sz)

    hists = []
    for occ, rgb in (
        (maps.front_occ, maps.front_rgb),
        (maps.side_occ, maps.side_rgb),
        (maps.top_occ, maps.top_rgb),
    ):
        hists.append(_hist(rgb[occ] if np.any(occ) else np.zeros((0, 3), dtype=np.uint8)))
    js_vals = [_js(hists[i], hists[j]) for i, j in ((0, 1), (0, 2), (1, 2))]
    js_max = max(js_vals) if js_vals else 0.0
    metrics["color_js"] = js_max
    if js_max > 0.30:
        failures.append("COLOR_JS")
    elif js_max > 0.15:
        warnings.append("COLOR_JS")

    metrics["source"] = source
    passed = not failures
    return {
        "pass": passed,
        "warnings": warnings,
        "failures": failures,
        "metrics": metrics,
        "ambiguity": "visual_hull_superset",
    }
