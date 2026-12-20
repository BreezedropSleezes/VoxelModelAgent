"""Orthographic three-view loading and visual-hull carving.

World axes (match procedural generators): X right, Y up, Z forward.

- Front (camera looking +Z from z=0): image u → X, v up → Y
- Side (object's right, camera looking −X): u → Z, v up → Y
- Top (looking down): image u → X, v down → +Z (toward front)

Background: transparent, or opaque near-white.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from svox.stylize.wu import wu_palette
from svox.volume import VoxelVolume

MAX_PALETTE = 16
AXIS_FAIL = 0.05
AXIS_BLEND = 0.02


@dataclass
class ViewMaps:
    """Occupancy / RGB indexed by world axes: front[x,y], side[z,y], top[x,z]."""

    front_occ: np.ndarray
    front_rgb: np.ndarray
    side_occ: np.ndarray
    side_rgb: np.ndarray
    top_occ: np.ndarray
    top_rgb: np.ndarray
    source_size: tuple[int, int, int] | None = None

    @property
    def size(self) -> tuple[int, int, int]:
        sx, sy = self.front_occ.shape
        sz = self.side_occ.shape[0]
        return sx, sy, sz


def _open_rgba(path: str | Path) -> Image.Image:
    return Image.open(path).convert("RGBA")


def infer_grid_size(front: str | Path, side: str | Path, top: str | Path) -> tuple[int, int, int]:
    fw, fh, sw, sh, tw, th = _raw_sizes(front, side, top)
    sx, sy, sz = _consistent_size(fw, fh, sw, sh, tw, th)
    if min(sx, sy, sz) < 1:
        raise ValueError(f"inferred size has a zero axis from views: front={fw, fh} side={sw, sh} top={tw, th}")
    if max(sx, sy, sz) > 64:
        raise ValueError(f"inferred size {sx, sy, sz} exceeds hard cap 64")
    return sx, sy, sz


def _raw_sizes(front: str | Path, side: str | Path, top: str | Path) -> tuple[int, int, int, int, int, int]:
    fw, fh = _open_rgba(front).size
    sw, sh = _open_rgba(side).size
    tw, th = _open_rgba(top).size
    return fw, fh, sw, sh, tw, th


def _rel_diff(a: int, b: int) -> float:
    m = max(a, b, 1)
    return abs(a - b) / m


def _consistent_size(fw: int, fh: int, sw: int, sh: int, tw: int, th: int) -> tuple[int, int, int]:
    pairs = (("X", fw, tw), ("Y", fh, sh), ("Z", sw, th))
    out: list[int] = []
    for name, a, b in pairs:
        d = _rel_diff(a, b)
        if d > AXIS_FAIL:
            raise ValueError(
                f"view axis {name} disagrees by {d:.1%} (>{AXIS_FAIL:.0%}): {a} vs {b}"
            )
        if d >= AXIS_BLEND:
            out.append(int(round((a + b) / 2)))
        else:
            out.append(a)
    return out[0], out[1], out[2]


def load_view_maps(
    front: str | Path,
    side: str | Path,
    top: str | Path,
    size: tuple[int, int, int],
) -> ViewMaps:
    sx, sy, sz = size
    fw, fh, sw, sh, tw, th = _raw_sizes(front, side, top)
    src = _consistent_size(fw, fh, sw, sh, tw, th)
    f_occ, f_rgb = _load_axes(front, sx, sy)
    s_occ, s_rgb = _load_axes(side, sz, sy)
    t_occ, t_rgb = _load_axes(top, sx, sz)
    return ViewMaps(
        front_occ=f_occ,
        front_rgb=f_rgb,
        side_occ=s_occ,
        side_rgb=s_rgb,
        top_occ=t_occ,
        top_rgb=t_rgb,
        source_size=src,
    )


def carve_visual_hull(maps: ViewMaps) -> VoxelVolume:
    sx, sy, sz = maps.size
    front = maps.front_occ[:, :, np.newaxis]
    side = maps.side_occ.transpose(1, 0)[np.newaxis, :, :]
    top = maps.top_occ[:, np.newaxis, :]
    occ = front & side & top

    colors, n_hits = _first_hit_colors(maps, occ)
    voxels = np.zeros((sx, sy, sz, 4), dtype=np.uint8)
    voxels[occ, 3] = 255
    shell = n_hits > 0
    voxels[shell, :3] = np.clip(np.round(colors[shell]), 0, 255).astype(np.uint8)
    return VoxelVolume(
        voxels=voxels,
        meta={
            "carve": "visual_hull_p1",
            "coloring": "first_hit",
            "shell_mask": shell,
        },
    )


def _first_hit_colors(maps: ViewMaps, occ: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Median RGB of views for which this voxel is the first solid along the ray."""
    sx, sy, sz = occ.shape
    acc = np.zeros((sx, sy, sz, 3, 3), dtype=np.float32)
    n = np.zeros((sx, sy, sz), dtype=np.uint8)

    has_f = occ.any(axis=2)
    z_hit = np.argmax(occ, axis=2)
    xs, ys = np.where(has_f)
    if xs.size:
        zs = z_hit[xs, ys]
        acc[xs, ys, zs, 0, :] = maps.front_rgb[xs, ys]
        n[xs, ys, zs] += 1

    has_s = occ.any(axis=0)
    x_from_right = np.argmax(occ[::-1, :, :], axis=0)
    x_hit = (sx - 1) - x_from_right
    ys, zs = np.where(has_s)
    if ys.size:
        xs = x_hit[ys, zs]
        slot = np.clip(n[xs, ys, zs], 0, 2)
        acc[xs, ys, zs, slot, :] = maps.side_rgb[zs, ys]
        n[xs, ys, zs] += 1

    has_t = occ.any(axis=1)
    y_from_top = np.argmax(occ[:, ::-1, :], axis=1)
    y_hit = (sy - 1) - y_from_top
    xs, zs = np.where(has_t)
    if xs.size:
        ys = y_hit[xs, zs]
        slot = np.clip(n[xs, ys, zs], 0, 2)
        acc[xs, ys, zs, slot, :] = maps.top_rgb[xs, zs]
        n[xs, ys, zs] += 1

    colors = np.zeros((sx, sy, sz, 3), dtype=np.float32)
    shell = n > 0
    if np.any(shell):
        for count in (1, 2, 3):
            m = n == count
            if not np.any(m):
                continue
            chunk = acc[m][:, :count, :]
            colors[m] = np.median(chunk, axis=1)
    return colors, n


def palette_from_maps(maps: ViewMaps, max_colors: int = MAX_PALETTE) -> list[tuple[int, int, int]]:
    chunks = []
    for occ, rgb in (
        (maps.front_occ, maps.front_rgb),
        (maps.side_occ, maps.side_rgb),
        (maps.top_occ, maps.top_rgb),
    ):
        if np.any(occ):
            chunks.append(rgb[occ])
    if not chunks:
        return [(128, 128, 128)]
    pix = np.concatenate(chunks, axis=0)
    return wu_palette(pix, max_colors)


def silhouette_iou(vol: VoxelVolume, maps: ViewMaps) -> float:
    occ = vol.occupied_mask()
    f = occ.any(axis=2)
    s = occ.any(axis=0).T  # (z, y) like side_occ
    t = occ.any(axis=1)
    ious = []
    for proj, src in ((f, maps.front_occ), (s, maps.side_occ), (t, maps.top_occ)):
        inter = np.count_nonzero(proj & src)
        union = np.count_nonzero(proj | src)
        ious.append(1.0 if union == 0 else inter / union)
    return float(min(ious))


def _load_axes(path: str | Path, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """Return occ/rgb with shape (width, height) = (u, v_up)."""
    im = _open_rgba(path)
    arr = _fit_rgba(im, width, height)
    arr = np.flip(arr, axis=0)
    arr = np.transpose(arr, (1, 0, 2))
    occ = _occupied(arr)
    return occ, arr[..., :3].copy()


def _fit_rgba(im: Image.Image, width: int, height: int) -> np.ndarray:
    """Uniform scale to fit (width, height); center on transparent. Never stretch."""
    sw, sh = im.size
    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    if sw <= 0 or sh <= 0 or width <= 0 or height <= 0:
        return canvas
    scale = min(width / sw, height / sh)
    nw = max(1, min(width, int(round(sw * scale))))
    nh = max(1, min(height, int(round(sh * scale))))
    src = np.asarray(im.convert("RGBA"))
    if nw == sw and nh == sh:
        fitted = src
    elif scale < 0.999:
        rgb = im.resize((nw, nh), Image.Resampling.BOX)
        occ_im = Image.fromarray(_occupied(src).astype(np.uint8) * 255, mode="L")
        occ_small = np.asarray(occ_im.resize((nw, nh), Image.Resampling.BOX))
        fitted = np.array(rgb.convert("RGBA"), copy=True)
        occ = occ_small >= int(0.35 * 255)
        fitted[..., 3] = np.where(occ, np.maximum(fitted[..., 3], 16), 0)
    else:
        fitted = np.asarray(im.resize((nw, nh), Image.Resampling.NEAREST).convert("RGBA"))
    x0 = (width - nw) // 2
    y0 = (height - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = fitted
    return canvas


def _occupied(rgba: np.ndarray) -> np.ndarray:
    a = rgba[..., 3]
    r = rgba[..., 0].astype(np.int16)
    g = rgba[..., 1].astype(np.int16)
    b = rgba[..., 2].astype(np.int16)
    alpha_hit = a >= 16
    near_white = (r >= 245) & (g >= 245) & (b >= 245)
    chroma = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    return alpha_hit & ~((near_white) & (chroma <= 10))
