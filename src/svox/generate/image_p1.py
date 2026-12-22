"""P1: carve a volume from orthographic front / side / top views."""

from __future__ import annotations

import random
from pathlib import Path

from svox.generate.mesh_voxelize import voxelize_mesh_file
from svox.job import JobSpec
from svox.views import carve_visual_hull, load_view_maps, palette_from_maps
from svox.volume import VoxelVolume


def generate(job: JobSpec, rng: random.Random) -> VoxelVolume:
    del rng  # deterministic given views + size
    images = job.images
    if images is None:
        raise ValueError("image_p1 requires images.front / images.side / images.top")
    for label, path in (("front", images.front), ("side", images.side), ("top", images.top)):
        if not path or not Path(path).is_file():
            raise ValueError(f"image_p1 missing {label} view file: {path}")

    vol: VoxelVolume | None = None
    preview_mesh = Path(images.front).parent / "preview.glb"
    if preview_mesh.is_file() and preview_mesh.stat().st_size > 128:
        try:
            max_res = max(job.params.size)
            vol = voxelize_mesh_file(
                preview_mesh,
                max_res=max_res,
                align_yaw=True,
                symmetry=bool(job.params.symmetry),
            )
            job.params.size = vol.size
        except Exception:
            vol = None

    maps = load_view_maps(images.front, images.side, images.top, job.params.size)
    if vol is None:
        vol = carve_visual_hull(maps)
    if vol.count_filled() <= 0:
        raise ValueError("image_p1 visual hull is empty (check backgrounds and view alignment)")

    k = int(job.params.palette_size or 8)
    palette = palette_from_maps(maps, max_colors=k)
    if job.params.palette is None:
        job.params.palette = palette
        job.params.palette_source = "reference"

    vol.meta.update(
        {
            "views": {"front": images.front, "side": images.side, "top": images.top},
            "view_maps": maps,
            "palette_extracted": [list(c) for c in palette],
            "color_denoise": bool(getattr(job.params, "color_denoise", True)),
        }
    )
    return vol
