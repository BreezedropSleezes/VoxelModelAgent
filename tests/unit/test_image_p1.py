from pathlib import Path

from PIL import Image

from svox.cli import main
from svox.export import export_all
from svox.generate import generate
from svox.normalize import normalize_job
from svox.stylize import stylize
from svox.validate import validate


def _write_solid_rgba(path: Path, width: int, height: int, rgba: tuple[int, int, int, int]) -> None:
    Image.new("RGBA", (width, height), rgba).save(path)


def _red_box_views(dir_path: Path) -> tuple[Path, Path, Path]:
    """8×10×6 solid box: front 8×10, side 6×10, top 8×6."""
    color = (200, 40, 40, 255)
    front = dir_path / "front.png"
    side = dir_path / "side.png"
    top = dir_path / "top.png"
    _write_solid_rgba(front, 8, 10, color)
    _write_solid_rgba(side, 6, 10, color)
    _write_solid_rgba(top, 8, 6, color)
    return front, side, top


def test_image_p1_carves_solid_box(tmp_path: Path) -> None:
    front, side, top = _red_box_views(tmp_path)
    job = normalize_job(
        image_front=str(front),
        image_side=str(side),
        image_top=str(top),
        formats=["vox", "qb", "glb"],
        job_id="box-p1",
        seed=1,
    )
    assert job.params.backend == "image_p1"
    assert job.params.size == (8, 10, 6)
    vol = stylize(generate(job), job)
    assert vol.count_filled() == 8 * 10 * 6
    assert float(vol.meta.get("silhouette_iou") or 0) >= 0.90
    written = export_all(vol, job, tmp_path / "out")
    assert written["vox"].read_bytes()[:4] == b"VOX "
    report = validate(vol, job, written)
    assert report.ok, report.errors


def test_image_p1_does_not_use_carrot_theme(tmp_path: Path) -> None:
    front, side, top = _red_box_views(tmp_path)
    job = normalize_job(
        image_front=str(front),
        image_side=str(side),
        image_top=str(top),
        job_id="not-carrot",
    )
    vol = generate(job)
    assert vol.meta.get("generator_backend") == "image_p1"
    assert job.params.theme == "image"


def test_image_p1_requires_all_three_views() -> None:
    try:
        normalize_job(backend="image_p1")
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "front" in str(exc).lower()


def test_cli_image_p1(tmp_path: Path) -> None:
    front, side, top = _red_box_views(tmp_path)
    out = tmp_path / "cli-out"
    code = main(
        [
            "run",
            "--front",
            str(front),
            "--side",
            str(side),
            "--top",
            str(top),
            "--out",
            str(out),
            "--id",
            "cli-box",
            "--formats",
            "vox,qb,glb",
        ]
    )
    assert code == 0
    assert (out / "cli-box.vox").stat().st_size > 0
