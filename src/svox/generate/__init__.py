"""Voxel generation strategies."""

from __future__ import annotations

import random
from typing import Callable

from svox.job import JobSpec
from svox.volume import VoxelVolume

from . import basket, carrot, crate, image_p1, stew

GeneratorFn = Callable[[JobSpec, random.Random], VoxelVolume]

GENERATORS: dict[str, GeneratorFn] = {
    "carrot": carrot.generate,
    "crate": crate.generate,
    "stew": stew.generate,
    "basket": basket.generate,
}


def generate(job: JobSpec) -> VoxelVolume:
    rng = random.Random(job.seed)
    backend = job.params.backend
    if backend == "image_p2":
        raise ValueError("image_p2 is not implemented; provide front/side/top views and use image_p1")
    if backend == "image_p1":
        vol = image_p1.generate(job, rng)
        used = "image_p1"
    else:
        theme = job.params.theme
        fn = GENERATORS.get(theme)
        if fn is None:
            known = ", ".join(sorted(GENERATORS))
            raise ValueError(
                f"no procedural generator for theme '{theme}' (known: {known}); "
                "open objects need front/side/top views (backend=image_p1)"
            )
        vol = fn(job, rng)
        used = "procedural"
    vol.meta.update(
        {
            "theme": job.params.theme,
            "seed": job.seed,
            "generator_backend": used,
            "palette_source": job.params.palette_source,
        }
    )
    return vol
