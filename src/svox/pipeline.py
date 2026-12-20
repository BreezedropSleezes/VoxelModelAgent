"""Shared generate → stylize → export → validate execute path."""

from __future__ import annotations

from pathlib import Path

from svox.export import export_all
from svox.generate import generate
from svox.job import JobSpec
from svox.stylize import stylize
from svox.validate import validate


def execute(job: JobSpec, out_dir: str | Path) -> dict:
    vol = generate(job)
    vol = stylize(vol, job)
    written = export_all(vol, job, out_dir)
    report = validate(vol, job, written)
    return {
        "job": job.to_dict(),
        "filled": vol.count_filled(),
        "size": list(vol.size),
        "outputs": {k: str(v) for k, v in written.items()},
        "validate": {"ok": report.ok, "errors": report.errors, "warnings": report.warnings},
        "silhouette_iou": vol.meta.get("silhouette_iou"),
        "generator_backend": vol.meta.get("generator_backend"),
    }
