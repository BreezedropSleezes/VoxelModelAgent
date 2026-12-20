import hashlib
import json
from pathlib import Path

from PIL import Image

from svox.concept.loop import pick_concept, run_s2
from svox.concept.paint import mock_concept_png
from svox.ingest import IngestFile, ingest
from svox.ortho.gates import score_viewset
from svox.ortho.pad import decode_rgba, pad_gray
from svox.ortho.pipeline import run_s3
from svox.runtime import load_runtime
from svox.views import infer_grid_size, load_view_maps


def _box_files() -> list[IngestFile]:
    root = Path(__file__).resolve().parents[2]
    box = root / "refs" / "examples" / "box"
    return [
        IngestFile.from_path(box / "front.png", slot="front"),
        IngestFile.from_path(box / "side.png", slot="side"),
        IngestFile.from_path(box / "top.png", slot="top"),
    ]


def test_gates_pass_on_fixture_box() -> None:
    root = Path(__file__).resolve().parents[2]
    box = root / "refs" / "examples" / "box"
    size = infer_grid_size(box / "front.png", box / "side.png", box / "top.png")
    maps = load_view_maps(box / "front.png", box / "side.png", box / "top.png", size)
    gates = score_viewset(maps, source="uploaded")
    assert gates["pass"], gates
    assert gates["metrics"]["hull_iou"] >= 0.85


def test_gates_fail_flat(tmp_path: Path) -> None:
    def solid(name: str, w: int, h: int) -> Path:
        p = tmp_path / name
        Image.new("RGBA", (w, h), (200, 40, 40, 255)).save(p)
        return p

    front, side, top = solid("f.png", 16, 16), solid("s.png", 2, 16), solid("t.png", 16, 2)
    maps = load_view_maps(front, side, top, (16, 16, 2))
    gates = score_viewset(maps, source="generated")
    assert gates["pass"] is False
    assert "FLAT" in gates["failures"]


def test_pad_gray_kills_magenta() -> None:
    im = Image.new("RGBA", (8, 8), (255, 0, 255, 255))
    im.putpixel((4, 4), (10, 20, 30, 255))
    out = pad_gray(im)
    px = out.getpixel((0, 0))
    assert px[:3] == (128, 128, 128)
    assert px[3] == 255


def test_uploaded_does_not_call_fal(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s3-up", jobs_root=tmp_path, prompt="red box", files=_box_files())
    bundle = json.loads((tmp_path / "s3-up" / "input_bundle.json").read_text(encoding="utf-8"))
    result = run_s3(runtime=rt, jobs_root=tmp_path, job_id="s3-up", bundle=bundle)
    assert result["ok"] is True
    assert result["source"] == "uploaded"
    assert result["used_fal"] is False
    assert result["ready_for_image_p1"] is True
    assert rt._mesh.calls == 0  # type: ignore[attr-defined]
    vs = json.loads((tmp_path / "s3-up" / "views.json").read_text(encoding="utf-8"))
    assert vs["schema"] == "svox.views.v1"
    assert vs["ready_for_image_p1"] is True
    assert max(vs["voxel_size"]) <= 64


def test_generated_does_not_freeze_concept_as_front(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s3-gen", jobs_root=tmp_path, prompt="一只带绿叶的胡萝卜", seed=3)
    bundle = json.loads((tmp_path / "s3-gen" / "input_bundle.json").read_text(encoding="utf-8"))
    s2 = run_s2(runtime=rt, jobs_root=tmp_path, job_id="s3-gen", bundle=bundle)
    pick = next(c for c in s2["candidates"] if c["hard_pass"])
    picked = pick_concept(jobs_root=tmp_path, job_id="s3-gen", pick_id=pick["id"])
    sheet = picked["concept_sheet"]
    before_mesh = rt._mesh.calls  # type: ignore[attr-defined]
    result = run_s3(
        runtime=rt,
        jobs_root=tmp_path,
        job_id="s3-gen",
        bundle=bundle,
        concept_sheet=sheet,
    )
    assert result["ok"] is True
    assert result["source"] == "generated"
    assert result["ready_for_image_p1"] is True
    assert result["can_confirm_c"] is True
    assert result["can_forge"] is False
    assert rt._mesh.calls == before_mesh + 1  # type: ignore[attr-defined]
    concept = (tmp_path / sheet["image_path"]).read_bytes()
    front = (tmp_path / "s3-gen" / "s3" / "front.png").read_bytes()
    assert hashlib.sha256(concept).hexdigest() != hashlib.sha256(front).hexdigest()
    assert decode_rgba(front).size[0] <= 64
    vs = json.loads((tmp_path / "s3-gen" / "views.json").read_text(encoding="utf-8"))
    assert vs["axis_mapping"]["visible_face_at"] == "z=0"
    assert vs["images"]["front"].endswith("s3/front.png")


def test_prod_missing_fal_key_thickness_unknown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("RECRAFT_API_TOKEN", "rc-test")
    monkeypatch.delenv("FAL_KEY", raising=False)
    png = mock_concept_png(1, subject="carrot with leafy top")
    img_path = tmp_path / "s3-miss" / "concept.png"
    img_path.parent.mkdir(parents=True)
    img_path.write_bytes(png)
    sheet = {
        "schema": "concept_sheet/1",
        "pick_id": "cnd_x",
        "image_path": "s3-miss/concept.png",
    }
    bundle = {
        "route": "research_then_concept",
        "status": "ready",
        "intent": {"prompt": "胡萝卜", "seed": 1},
        "artifacts": [],
    }
    (tmp_path / "s3-miss" / "input_bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
    rt = load_runtime(mode="prod")
    result = run_s3(
        runtime=rt,
        jobs_root=tmp_path,
        job_id="s3-miss",
        bundle=bundle,
        concept_sheet=sheet,
    )
    assert result["status"] == "thickness_unknown"
    assert result["ready_for_image_p1"] is False
    assert result["can_confirm_c"] is False
    assert "FAL_KEY" in (result["message"] or "")
    assert result.get("views") is None
