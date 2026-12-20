"""Direct 3D colored-mesh voxelization for S4 when S3 produced a real 3D mesh."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from svox.ortho.render import load_mesh
from svox.volume import VoxelVolume


def _mesh_vertex_rgb(mesh: Any, n_verts: int) -> np.ndarray:
    visual = getattr(mesh, "visual", None)
    cols = getattr(visual, "vertex_colors", None) if visual is not None else None
    if cols is None or len(cols) != n_verts:
        return np.broadcast_to(np.array([[180, 140, 100]], dtype=np.float32), (n_verts, 3)).copy()
    arr = np.asarray(cols)
    return arr[:, :3].astype(np.float32)


def _fill_enclosed_interior(occ: np.ndarray, rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """6-connected flood fill from outside air; only enclosed cavities become solid."""
    sx, sy, sz = occ.shape
    pad = np.zeros((sx + 2, sy + 2, sz + 2), dtype=bool)
    pad[1:-1, 1:-1, 1:-1] = occ
    ext = np.zeros_like(pad)
    q: deque[tuple[int, int, int]] = deque([(0, 0, 0)])
    ext[0, 0, 0] = True
    px, py, pz = pad.shape
    while q:
        x, y, z = q.popleft()
        if x > 0 and not pad[x - 1, y, z] and not ext[x - 1, y, z]:
            ext[x - 1, y, z] = True
            q.append((x - 1, y, z))
        if x + 1 < px and not pad[x + 1, y, z] and not ext[x + 1, y, z]:
            ext[x + 1, y, z] = True
            q.append((x + 1, y, z))
        if y > 0 and not pad[x, y - 1, z] and not ext[x, y - 1, z]:
            ext[x, y - 1, z] = True
            q.append((x, y - 1, z))
        if y + 1 < py and not pad[x, y + 1, z] and not ext[x, y + 1, z]:
            ext[x, y + 1, z] = True
            q.append((x, y + 1, z))
        if z > 0 and not pad[x, y, z - 1] and not ext[x, y, z - 1]:
            ext[x, y, z - 1] = True
            q.append((x, y, z - 1))
        if z + 1 < pz and not pad[x, y, z + 1] and not ext[x, y, z + 1]:
            ext[x, y, z + 1] = True
            q.append((x, y, z + 1))

    cavity = (~occ) & (~ext[1:-1, 1:-1, 1:-1])
    if not np.any(cavity):
        return occ, rgb
    out_occ = occ | cavity
    out_rgb = rgb.copy()
    mean_rgb = np.mean(rgb[occ], axis=0).astype(np.uint8) if np.any(occ) else np.array([180, 140, 100], dtype=np.uint8)
    out_rgb[cavity] = mean_rgb
    return out_occ, out_rgb


def voxelize_mesh_bytes(
    glb_bytes: bytes,
    *,
    max_res: int = 24,
    size: tuple[int, int, int] | None = None,
) -> VoxelVolume:
    """Voxelize a GLB or TokenHub OBJ-zip directly into a full-color 3D VoxelVolume."""
    mesh = load_mesh(glb_bytes)
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    if verts.size == 0 or faces.size == 0:
        raise ValueError("mesh_voxelize: empty mesh")

    v_rgb = _mesh_vertex_rgb(mesh, verts.shape[0])
    lo = verts.min(axis=0)
    hi = verts.max(axis=0)
    span = np.maximum(hi - lo, 1e-6)
    max_extent = float(np.max(span))

    cap = max(8, min(64, int(max_res)))
    if size is not None:
        sx, sy, sz = (max(8, min(64, int(v))) for v in size)
        target_cap = min(sx, sy, sz)
        # Keep true aspect ratio inside the requested bounding box
        scale = min((sx - 1e-3) / span[0], (sy - 1e-3) / span[1], (sz - 1e-3) / span[2])
        if max_res:
            scale = min(scale, (cap - 1e-3) / max_extent)
        dims = np.maximum(1, np.ceil(span * scale).astype(int))
        gx, gy, gz = int(dims[0]), int(dims[1]), int(dims[2])
        if target_cap >= max(gx, gy, gz):
            sx, sy, sz = gx, gy, gz
    else:
        scale = (cap - 1e-3) / max_extent
        dims = np.maximum(1, np.ceil(span * scale).astype(int))
        sx, sy, sz = int(dims[0]), int(dims[1]), int(dims[2])

    # Transform vertices into [0, sx/sy/sz) grid coordinates, bottom-grounded on Y=0
    p = (verts - lo) * scale
    p[:, 0] += max(0.0, (sx - span[0] * scale) * 0.5)
    p[:, 2] += max(0.0, (sz - span[2] * scale) * 0.5)

    # Vectorized barycentric surface sampling (dense enough so no triangle skips a voxel)
    v0 = p[faces[:, 0]]
    v1 = p[faces[:, 1]]
    v2 = p[faces[:, 2]]
    c0 = v_rgb[faces[:, 0]]
    c1 = v_rgb[faces[:, 1]]
    c2 = v_rgb[faces[:, 2]]

    # 3 fixed barycentric patterns: vertices, edge midpoints, centroid, plus extra for large triangles
    edge_len = np.maximum.reduce(
        [
            np.linalg.norm(v1 - v0, axis=1),
            np.linalg.norm(v2 - v1, axis=1),
            np.linalg.norm(v0 - v2, axis=1),
        ]
    )

    pts_list: list[np.ndarray] = [p]
    col_list: list[np.ndarray] = [v_rgb]

    # Always sample centroids and edge midpoints for every triangle
    pts_list.extend(
        [
            (v0 + v1 + v2) / 3.0,
            (v0 + v1) * 0.5,
            (v1 + v2) * 0.5,
            (v2 + v0) * 0.5,
        ]
    )
    col_list.extend(
        [
            (c0 + c1 + c2) / 3.0,
            (c0 + c1) * 0.5,
            (c1 + c2) * 0.5,
            (c2 + c0) * 0.5,
        ]
    )

    # Subdivide any triangles larger than 0.8 voxels
    big_mask = edge_len > 0.8
    if np.any(big_mask):
        b_v0, b_v1, b_v2 = v0[big_mask], v1[big_mask], v2[big_mask]
        b_c0, b_c1, b_c2 = c0[big_mask], c1[big_mask], c2[big_mask]
        max_steps = int(min(16, max(2, np.ceil(float(edge_len[big_mask].max()) * 2.0))))
        us = []
        vs = []
        for i in range(max_steps + 1):
            for j in range(max_steps + 1 - i):
                us.append(i / max_steps)
                vs.append(j / max_steps)
        u_arr = np.asarray(us, dtype=np.float32)[None, :, None]
        v_arr = np.asarray(vs, dtype=np.float32)[None, :, None]
        w_arr = 1.0 - u_arr - v_arr
        sub_p = (w_arr * b_v0[:, None, :] + u_arr * b_v1[:, None, :] + v_arr * b_v2[:, None, :]).reshape(-1, 3)
        sub_c = (w_arr * b_c0[:, None, :] + u_arr * b_c1[:, None, :] + v_arr * b_c2[:, None, :]).reshape(-1, 3)
        pts_list.append(sub_p)
        col_list.append(sub_c)

    all_pts = np.concatenate(pts_list, axis=0)
    all_col = np.concatenate(col_list, axis=0)

    ix = np.clip(np.floor(all_pts[:, 0]).astype(np.int32), 0, sx - 1)
    iy = np.clip(np.floor(all_pts[:, 1]).astype(np.int32), 0, sy - 1)
    iz = np.clip(np.floor(all_pts[:, 2]).astype(np.int32), 0, sz - 1)

    flat = (ix * sy + iy) * sz + iz
    n_cells = sx * sy * sz
    counts = np.bincount(flat, minlength=n_cells)
    occ_flat = counts > 0

    rgb_flat = np.zeros((n_cells, 3), dtype=np.uint8)
    nz = np.nonzero(occ_flat)[0]
    for ch in range(3):
        sums = np.bincount(flat, weights=all_col[:, ch], minlength=n_cells)
        rgb_flat[nz, ch] = np.clip(np.round(sums[nz] / counts[nz]), 0, 255).astype(np.uint8)

    occ = occ_flat.reshape((sx, sy, sz))
    rgb = rgb_flat.reshape((sx, sy, sz, 3))
    occ, rgb = _fill_enclosed_interior(occ, rgb)

    voxels = np.zeros((sx, sy, sz, 4), dtype=np.uint8)
    voxels[occ, :3] = rgb[occ]
    voxels[occ, 3] = 255
    return VoxelVolume(
        voxels=voxels,
        meta={
            "carve": "mesh_voxelize",
            "coloring": "mesh_texture",
            "max_res": cap,
        },
    )


def voxelize_mesh_file(
    mesh_path: str | Path,
    *,
    max_res: int = 24,
    size: tuple[int, int, int] | None = None,
) -> VoxelVolume:
    return voxelize_mesh_bytes(Path(mesh_path).read_bytes(), max_res=max_res, size=size)
