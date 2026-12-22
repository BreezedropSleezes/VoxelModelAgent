"""Unit tests for S4 voxel polish: yaw alignment, X symmetry, and surface color denoising."""

from __future__ import annotations

import numpy as np

from svox.generate.mesh_voxelize import _align_mesh_yaw, _apply_symmetry_x
from svox.stylize import denoise_surface_colors
from svox.volume import VoxelVolume


def test_align_mesh_yaw_straightens_rotated_box() -> None:
    # Build an elongated rectangular prism rotated by 22 degrees around Y
    xs = np.linspace(-1.0, 1.0, 10)
    ys = np.linspace(0.0, 1.0, 4)
    zs = np.linspace(-0.4, 0.4, 6)
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    pts = np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1).astype(np.float32)

    rad = np.deg2rad(22.0)
    rot = pts.copy()
    rot[:, 0] = pts[:, 0] * np.cos(rad) - pts[:, 2] * np.sin(rad)
    rot[:, 2] = pts[:, 0] * np.sin(rad) + pts[:, 2] * np.cos(rad)

    aligned, yaw_deg = _align_mesh_yaw(rot)
    assert abs(yaw_deg) >= 18.0
    # After alignment, XZ AABB area should shrink back close to 2.0 * 0.8 = 1.6
    span_x = float(aligned[:, 0].max() - aligned[:, 0].min())
    span_z = float(aligned[:, 2].max() - aligned[:, 2].min())
    assert span_x * span_z < 1.75


def test_align_mesh_yaw_leaves_cylinder_untouched() -> None:
    angles = np.linspace(0, 2 * np.pi, 180, endpoint=False)
    pts = np.stack([np.cos(angles), np.zeros_like(angles), np.sin(angles)], axis=1).astype(np.float32)
    pts2 = np.concatenate([pts, pts + np.array([0.0, 1.0, 0.0], dtype=np.float32)], axis=0)
    _, yaw_deg = _align_mesh_yaw(pts2)
    assert yaw_deg == 0.0


def test_apply_symmetry_x_mirrors_fuller_half() -> None:
    occ = np.zeros((10, 6, 6), dtype=bool)
    rgb = np.zeros((10, 6, 6, 3), dtype=np.uint8)
    # Left half (x=1..4) has a green block; right half only has 1 voxel at x=8
    occ[1:5, 1:4, 1:4] = True
    rgb[1:5, 1:4, 1:4] = (60, 150, 70)
    occ[8, 1, 1] = True
    rgb[8, 1, 1] = (200, 40, 40)

    sym_occ, sym_rgb = _apply_symmetry_x(occ, rgb)
    # Bounding box is x=1..8 (mid=4.5); x=1 mirrors to x=8, x=2 to x=7, etc.
    for x in range(1, 9):
        mx = 9 - x
        assert np.array_equal(sym_occ[x], sym_occ[mx])
        assert np.array_equal(sym_rgb[x], sym_rgb[mx])


def test_denoise_surface_colors_removes_single_speckle_and_keeps_blocks() -> None:
    vol = VoxelVolume.empty((10, 10, 10))
    orange = (224, 122, 47, 255)
    green = (62, 122, 58, 255)
    speckle = (200, 20, 180, 255)
    vol.fill_box(1, 1, 1, 9, 6, 9, orange)
    # 3x3 green stem on top (should stay intact)
    vol.fill_box(4, 6, 4, 7, 9, 7, green)
    # Single isolated purple speckle on front face (should be replaced by orange)
    vol.set(4, 3, 1, speckle)

    changed = denoise_surface_colors(vol, rounds=1)
    assert changed >= 1
    assert tuple(int(c) for c in vol.voxels[4, 3, 1]) == orange
    # Green stem must remain green
    assert tuple(int(c) for c in vol.voxels[5, 7, 5]) == green
