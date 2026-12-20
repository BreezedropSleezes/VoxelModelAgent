"""Minimal binary glTF (.glb) exporter — exposed-face voxel meshing with vertex colors & normals."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np

from svox.volume import VoxelVolume

# Six outward-facing unit-cube faces: (axis, step, normal, 4 CCW corner offsets)
_FACES: tuple[tuple[int, int, tuple[float, float, float], tuple[tuple[float, float, float], ...]], ...] = (
    (0, 1, (1.0, 0.0, 0.0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    (0, -1, (-1.0, 0.0, 0.0), ((0, 0, 1), (0, 1, 1), (0, 1, 0), (0, 0, 0))),
    (1, 1, (0.0, 1.0, 0.0), ((0, 1, 1), (1, 1, 1), (1, 1, 0), (0, 1, 0))),
    (1, -1, (0.0, -1.0, 0.0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    (2, 1, (0.0, 0.0, 1.0), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
    (2, -1, (0.0, 0.0, -1.0), ((1, 0, 0), (0, 0, 0), (0, 1, 0), (1, 1, 0))),
)


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _pad4(data: bytes) -> bytes:
    return data + (b"\x00" * (_align4(len(data)) - len(data)))


def _build_exposed_mesh(vol: VoxelVolume) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Return (positions, normals, colors, indices) for all faces adjacent to empty space."""
    vox = vol.voxels
    occ = vox[..., 3] > 0
    if not np.any(occ):
        pos = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)
        nrm = np.array([[0.0, 0.0, 1.0]] * 3, dtype=np.float32)
        col = np.array([[1.0, 0.0, 1.0]] * 3, dtype=np.float32)
        idx = np.array([0, 1, 2], dtype=np.uint16)
        return pos, nrm, col, idx

    # Pad occupancy by 1 voxel of air on every side so boundary checks are uniform
    sx, sy, sz = occ.shape
    padded = np.zeros((sx + 2, sy + 2, sz + 2), dtype=bool)
    padded[1:-1, 1:-1, 1:-1] = occ

    pos_chunks: list[np.ndarray] = []
    nrm_chunks: list[np.ndarray] = []
    col_chunks: list[np.ndarray] = []
    total_quads = 0

    for axis, step, normal, corners in _FACES:
        if axis == 0:
            nbr = padded[1 + step : sx + 1 + step, 1:-1, 1:-1]
        elif axis == 1:
            nbr = padded[1:-1, 1 + step : sy + 1 + step, 1:-1]
        else:
            nbr = padded[1:-1, 1:-1, 1 + step : sz + 1 + step]
        exposed = occ & (~nbr)
        xs, ys, zs = np.nonzero(exposed)
        n = len(xs)
        if n == 0:
            continue
        origins = np.stack([xs, ys, zs], axis=1).astype(np.float32)  # (n, 3)
        offs = np.asarray(corners, dtype=np.float32)  # (4, 3)
        quad_pos = (origins[:, None, :] + offs[None, :, :]).reshape(-1, 3)
        quad_nrm = np.broadcast_to(np.asarray(normal, dtype=np.float32), (n * 4, 3)).copy()
        rgb = vox[xs, ys, zs, :3].astype(np.float32) / 255.0
        quad_col = np.repeat(rgb, 4, axis=0)
        pos_chunks.append(quad_pos)
        nrm_chunks.append(quad_nrm)
        col_chunks.append(quad_col)
        total_quads += n

    positions = np.concatenate(pos_chunks, axis=0).astype("<f4", copy=False)
    normals = np.concatenate(nrm_chunks, axis=0).astype("<f4", copy=False)
    colors = np.concatenate(col_chunks, axis=0).astype("<f4", copy=False)

    n_verts = positions.shape[0]
    base = (np.arange(total_quads, dtype=np.uint32) * 4)[:, None]
    quad_tri = np.array([[0, 1, 2, 0, 2, 3]], dtype=np.uint32)
    indices_u32 = (base + quad_tri).reshape(-1)
    indices = indices_u32.astype("<u2") if n_verts < 65536 else indices_u32.astype("<u4")
    return positions, normals, colors, indices


def write_glb(vol: VoxelVolume, path: str | Path) -> None:
    """
    Build a binary glTF 2.0 (.glb) containing all exposed voxel faces with vertex colors and normals.
    No voxel cap — interior voxels are culled so full 64^3 volumes stay compact and fast.
    """
    positions, normals, colors, indices = _build_exposed_mesh(vol)
    n_verts = int(positions.shape[0])
    n_idx = int(indices.shape[0])
    idx_ctype = 5123 if indices.dtype.itemsize == 2 else 5125

    idx_raw = indices.tobytes()
    pos_raw = positions.tobytes()
    nrm_raw = normals.tobytes()
    col_raw = colors.tobytes()

    idx_bytes = _pad4(idx_raw)
    pos_bytes = _pad4(pos_raw)
    nrm_bytes = _pad4(nrm_raw)
    col_bytes = _pad4(col_raw)
    bin_chunk = idx_bytes + pos_bytes + nrm_bytes + col_bytes

    pos_offset = len(idx_bytes)
    nrm_offset = pos_offset + len(pos_bytes)
    col_offset = nrm_offset + len(nrm_bytes)

    pos_min = [float(v) for v in positions.min(axis=0)]
    pos_max = [float(v) for v in positions.max(axis=0)]

    gltf = {
        "asset": {"version": "2.0", "generator": "svox-mvp"},
        "buffers": [{"byteLength": len(bin_chunk)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(idx_raw), "target": 34963},
            {"buffer": 0, "byteOffset": pos_offset, "byteLength": len(pos_raw), "target": 34962},
            {"buffer": 0, "byteOffset": nrm_offset, "byteLength": len(nrm_raw), "target": 34962},
            {"buffer": 0, "byteOffset": col_offset, "byteLength": len(col_raw), "target": 34962},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": idx_ctype,
                "count": n_idx,
                "type": "SCALAR",
                "max": [n_verts - 1],
                "min": [0],
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": n_verts,
                "type": "VEC3",
                "max": pos_max,
                "min": pos_min,
            },
            {
                "bufferView": 2,
                "componentType": 5126,
                "count": n_verts,
                "type": "VEC3",
            },
            {
                "bufferView": 3,
                "componentType": 5126,
                "count": n_verts,
                "type": "VEC3",
            },
        ],
        "materials": [
            {
                "name": "vertex-color",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1, 1, 1, 1],
                    "metallicFactor": 0.0,
                    "roughnessFactor": 1.0,
                },
                "extra": {"note": "colors via COLOR_0"},
            }
        ],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 1, "NORMAL": 2, "COLOR_0": 3},
                        "indices": 0,
                        "mode": 4,
                        "material": 0,
                    }
                ]
            }
        ],
        "nodes": [{"mesh": 0, "name": "voxels"}],
        "scenes": [{"nodes": [0]}],
        "scene": 0,
    }

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_bytes = json_bytes + (b" " * (_align4(len(json_bytes)) - len(json_bytes)))

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    json_chunk = struct.pack("<I4s", len(json_bytes), b"JSON") + json_bytes
    bin_chunk_full = struct.pack("<I4s", len(bin_chunk), b"BIN\x00") + bin_chunk

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + json_chunk + bin_chunk_full)
