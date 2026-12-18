"""Orthographic software render of a GLB. No diffusion, no CUDA."""

from __future__ import annotations

import io
from pathlib import Path
import tempfile
from typing import Any
import zipfile

import numpy as np
from PIL import Image


class RenderError(RuntimeError):
    pass


def _extract_scene_from_zip(blob: bytes, trimesh_mod: Any) -> Any:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    dest = (root / info.filename).resolve()
                    dest.relative_to(root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(info))
        except Exception as exc:
            raise RenderError(f"RENDER_FAILED: invalid 3D zip archive ({exc})") from exc
        model_path = None
        for ext in ("*.glb", "*.gltf", "*.obj", "*.ply", "*.stl"):
            found = sorted(root.rglob(ext))
            if found:
                model_path = found[0]
                break
        if model_path is None:
            raise RenderError("RENDER_FAILED: zip archive contains no supported 3D mesh")
        scene = trimesh_mod.load(str(model_path), force="scene")
        # Bake TextureVisuals into vertex colors while extracted texture files are still on disk
        return _scene_to_colored_mesh(scene, trimesh_mod)


def _scene_to_colored_mesh(scene: Any, trimesh_mod: Any) -> Any:
    if isinstance(scene, trimesh_mod.Trimesh):
        mesh = scene
    elif hasattr(scene, "to_geometry"):
        mesh = scene.to_geometry()
    else:
        dumped = scene.dump(concatenate=True) if hasattr(scene, "dump") else None
        mesh = dumped if dumped is not None else scene
    if not hasattr(mesh, "vertices") or not hasattr(mesh, "faces"):
        raise RenderError("RENDER_FAILED: no triangles in 3D asset")
    if getattr(mesh, "visual", None) is not None and hasattr(mesh.visual, "to_color"):
        try:
            mesh.visual = mesh.visual.to_color()
        except Exception:
            pass
    return mesh


def load_mesh(glb: bytes) -> Any:
    try:
        import trimesh
    except ImportError as exc:
        raise RenderError("RENDER_FAILED: trimesh is not installed") from exc
    if glb[:2] == b"PK":
        return _extract_scene_from_zip(glb, trimesh)
    try:
        scene = trimesh.load(io.BytesIO(glb), file_type="glb", force="scene")
    except Exception as exc:
        raise RenderError(f"RENDER_FAILED: {exc}") from exc
    return _scene_to_colored_mesh(scene, trimesh)


def render_views(glb: bytes, *, size: int = 512) -> dict[str, Image.Image]:
    mesh = load_mesh(glb)
    verts = np.asarray(mesh.vertices, dtype=np.float32)
    faces = np.asarray(mesh.faces, dtype=np.int32)
    if verts.size == 0 or faces.size == 0:
        raise RenderError("RENDER_FAILED: empty mesh")
    colors = _vertex_colors(mesh, verts.shape[0])
    return {
        "front": _raster(verts, faces, colors, mode="front", size=size),
        "side": _raster(verts, faces, colors, mode="side", size=size),
        "top": _raster(verts, faces, colors, mode="top", size=size),
    }


def _vertex_colors(mesh: Any, n: int) -> np.ndarray:
    visual = getattr(mesh, "visual", None)
    cols = None
    if visual is not None:
        cols = getattr(visual, "vertex_colors", None)
    if cols is None or len(cols) != n:
        return np.broadcast_to(np.array([[180, 120, 70, 255]], dtype=np.uint8), (n, 4)).copy()
    arr = np.asarray(cols)
    if arr.shape[1] == 3:
        a = np.full((n, 1), 255, dtype=np.uint8)
        arr = np.concatenate([arr[:, :3], a], axis=1)
    return arr.astype(np.uint8)


def _raster(
    verts: np.ndarray,
    faces: np.ndarray,
    colors: np.ndarray,
    *,
    mode: str,
    size: int,
) -> Image.Image:
    # Fit AABB into a square with margin. World: X right, Y up, Z forward.
    lo = verts.min(axis=0)
    hi = verts.max(axis=0)
    center = (lo + hi) / 2.0
    extent = float(np.max(hi - lo)) or 1.0
    scale = 0.84 * (size - 1) / extent
    p = (verts - center) * scale
    # Project to image u, v_up, depth (smaller = closer)
    if mode == "front":
        u, v_up, depth = p[:, 0], p[:, 1], p[:, 2]
    elif mode == "side":
        # camera at +X looking −X; left = z=0 (front), right = +Z
        u, v_up, depth = p[:, 2], p[:, 1], -p[:, 0]
    else:
        # top: PNG bottom = z=0 (front), PNG top = +Z
        u, v_up, depth = p[:, 0], p[:, 2], -p[:, 1]

    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    # v_up at bottom of PNG after we store row 0 as top: row = (size-1) - (cy + v_up)
    xs = cx + u
    ys = cy - v_up

    zbuf = np.full((size, size), np.inf, dtype=np.float32)
    out = np.zeros((size, size, 4), dtype=np.uint8)
    v0 = faces[:, 0]
    v1 = faces[:, 1]
    v2 = faces[:, 2]
    tri = np.stack(
        [
            np.stack([xs[v0], ys[v0], depth[v0]], axis=1),
            np.stack([xs[v1], ys[v1], depth[v1]], axis=1),
            np.stack([xs[v2], ys[v2], depth[v2]], axis=1),
        ],
        axis=1,
    )
    c0, c1, c2 = colors[v0], colors[v1], colors[v2]
    for i in range(tri.shape[0]):
        _fill_triangle(out, zbuf, tri[i], c0[i], c1[i], c2[i], size)
    return Image.fromarray(out)


def _fill_triangle(
    out: np.ndarray,
    zbuf: np.ndarray,
    pts: np.ndarray,
    c0: np.ndarray,
    c1: np.ndarray,
    c2: np.ndarray,
    size: int,
) -> None:
    x0, y0, z0 = (float(v) for v in pts[0])
    x1, y1, z1 = (float(v) for v in pts[1])
    x2, y2, z2 = (float(v) for v in pts[2])
    minx = max(0, int(np.floor(min(x0, x1, x2))))
    maxx = min(size - 1, int(np.ceil(max(x0, x1, x2))))
    miny = max(0, int(np.floor(min(y0, y1, y2))))
    maxy = min(size - 1, int(np.ceil(max(y0, y1, y2))))
    if minx > maxx or miny > maxy:
        return
    denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    if abs(denom) < 1e-8:
        return
    yy, xx = np.mgrid[miny : maxy + 1, minx : maxx + 1]
    w0 = ((y1 - y2) * (xx - x2) + (x2 - x1) * (yy - y2)) / denom
    w1 = ((y2 - y0) * (xx - x2) + (x0 - x2) * (yy - y2)) / denom
    w2 = 1.0 - w0 - w1
    inside = (w0 >= -1e-5) & (w1 >= -1e-5) & (w2 >= -1e-5)
    if not np.any(inside):
        return
    z = w0 * z0 + w1 * z1 + w2 * z2
    sl = zbuf[miny : maxy + 1, minx : maxx + 1]
    closer = inside & (z < sl)
    if not np.any(closer):
        return
    sl[closer] = z[closer]
    col = (
        w0[..., None] * c0.astype(np.float32)
        + w1[..., None] * c1.astype(np.float32)
        + w2[..., None] * c2.astype(np.float32)
    )
    patch = out[miny : maxy + 1, minx : maxx + 1]
    rgb = np.clip(col[..., :3], 0, 255).astype(np.uint8)
    patch[..., :3][closer] = rgb[closer]
    patch[..., 3][closer] = 255
