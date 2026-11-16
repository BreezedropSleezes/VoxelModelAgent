import struct
from pathlib import Path

from PIL import Image

from svox.export.qb import write_qb
from svox.generate import generate
from svox.normalize import normalize_job
from svox.stylize import fill_enclosed_cavities, stylize
from svox.views import carve_visual_hull, infer_grid_size, load_view_maps
from svox.volume import VoxelVolume


def _solid(path: Path, w: int, h: int, rgb: tuple[int, int, int]) -> None:
    Image.new("RGBA", (w, h), rgb + (255,)).save(path)


def test_first_hit_uses_visible_view_not_average(tmp_path: Path) -> None:
    front, side, top = tmp_path / "f.png", tmp_path / "s.png", tmp_path / "t.png"
    _solid(front, 8, 10, (200, 0, 0))
    _solid(side, 6, 10, (0, 200, 0))
    _solid(top, 8, 6, (0, 0, 200))
    maps = load_view_maps(front, side, top, (8, 10, 6))
    vol = carve_visual_hull(maps)
    assert vol.count_filled() == 8 * 10 * 6
    assert tuple(int(c) for c in vol.voxels[3, 5, 0, :3]) == (200, 0, 0)
    assert tuple(int(c) for c in vol.voxels[7, 5, 3, :3]) == (0, 200, 0)
    assert tuple(int(c) for c in vol.voxels[3, 9, 3, :3]) == (0, 0, 200)
    # interior is occupied but not a first-hit
    assert int(vol.voxels[3, 5, 3, 3]) == 255
    assert tuple(int(c) for c in vol.voxels[3, 5, 3, :3]) == (0, 0, 0)


def test_axis_mismatch_fails(tmp_path: Path) -> None:
    front, side, top = tmp_path / "f.png", tmp_path / "s.png", tmp_path / "t.png"
    _solid(front, 12, 20, (200, 40, 40))
    _solid(side, 30, 30, (200, 40, 40))
    _solid(top, 12, 12, (200, 40, 40))
    try:
        infer_grid_size(front, side, top)
        assert False, "expected axis disagreement"
    except ValueError as exc:
        assert "axis" in str(exc).lower() or "disagrees" in str(exc).lower()


def test_solid_box_still_480_after_stylize(tmp_path: Path) -> None:
    front, side, top = tmp_path / "f.png", tmp_path / "s.png", tmp_path / "t.png"
    _solid(front, 8, 10, (200, 40, 40))
    _solid(side, 6, 10, (200, 40, 40))
    _solid(top, 8, 6, (200, 40, 40))
    job = normalize_job(
        image_front=str(front),
        image_side=str(side),
        image_top=str(top),
        job_id="box-480",
        seed=1,
    )
    vol = stylize(generate(job), job)
    assert vol.count_filled() == 480
    assert vol.meta.get("stylize", {}).get("palette_algo") == "wu"


def test_enclosed_cavity_fills_hollow_box() -> None:
    vol = VoxelVolume.empty((8, 8, 8))
    vol.fill_box(1, 1, 1, 7, 7, 7, (200, 40, 40, 255), hollow=True, thickness=1)
    before = vol.count_filled()
    filled = fill_enclosed_cavities(vol)
    assert filled == 4 * 4 * 4
    assert vol.count_filled() == before + filled
    assert int(vol.voxels[4, 4, 4, 3]) == 255


def test_open_cavity_stays_open() -> None:
    vol = VoxelVolume.empty((8, 8, 8))
    vol.fill_box(1, 1, 1, 7, 7, 7, (200, 40, 40, 255), hollow=True, thickness=1)
    vol.voxels[4, 4, 1] = (0, 0, 0, 0)
    filled = fill_enclosed_cavities(vol)
    assert filled == 0
    assert int(vol.voxels[4, 4, 4, 3]) == 0


def test_qb_visibility_mask_encoded_zero(tmp_path: Path) -> None:
    vol = VoxelVolume.empty((4, 4, 4))
    vol.fill_box(0, 0, 0, 4, 4, 4, (10, 20, 30, 255))
    path = tmp_path / "t.qb"
    write_qb(vol, path, name="box")
    data = path.read_bytes()
    version, color, z_up, compressed, vis, nmat = struct.unpack_from("<6I", data)
    assert version == 0x0101
    assert color == 0
    assert z_up == 1
    assert compressed == 0
    assert vis == 0
    assert nmat == 1
