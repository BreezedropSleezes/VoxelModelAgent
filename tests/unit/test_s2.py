import json
from pathlib import Path

from PIL import Image

from svox.concept.gate import score_candidate
from svox.concept.loop import pick_concept, run_s2
from svox.concept.paint import decode_rgba, key_magenta, mock_concept_png
from svox.concept.tools import ConceptTools, ToolError
from svox.ingest import ingest
from svox.runtime import load_runtime


def _box_files():
    root = Path(__file__).resolve().parents[2]
    box = root / "refs" / "examples" / "box"
    from svox.ingest import IngestFile

    return [
        IngestFile.from_path(box / "front.png", slot="front"),
        IngestFile.from_path(box / "side.png", slot="side"),
        IngestFile.from_path(box / "top.png", slot="top"),
    ]


def test_mock_concept_passes_gate_b() -> None:
    png = mock_concept_png(42, subject="carrot with leafy top")
    im = key_magenta(decode_rgba(png))
    assert im.size == (1024, 1024)
    gate = score_candidate(
        im,
        describe={"object": "carrot with leafy top", "flags": [], "viewpoint": "three_quarter"},
        subject="carrot with leafy top",
    )
    assert gate["hard_pass"], gate
    assert 0.18 <= gate["metrics"]["fg_coverage"] <= 0.62


def test_interactive_pick_writes_concept_sheet(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-carrot", jobs_root=tmp_path, prompt="一只带绿叶的胡萝卜", seed=7)
    bundle = json.loads((tmp_path / "s2-carrot" / "input_bundle.json").read_text(encoding="utf-8"))
    result = run_s2(runtime=rt, jobs_root=tmp_path, job_id="s2-carrot", bundle=bundle)
    assert result["status"] == "wait_pick"
    passing = [c for c in result["candidates"] if c["hard_pass"]]
    assert len(passing) >= 1
    assert len(result["candidates"]) == 4
    pngs = list((tmp_path / "s2-carrot" / "concepts").rglob("*.png"))
    assert len(pngs) == 4
    assert "can_forge" not in result or result.get("can_forge") is False
    picked = pick_concept(jobs_root=tmp_path, job_id="s2-carrot", pick_id=passing[0]["id"])
    assert picked["can_forge"] is False
    assert "外观锁了" in picked["message"]
    sheet = json.loads((tmp_path / "s2-carrot" / "concept_sheet.json").read_text(encoding="utf-8"))
    assert sheet["schema"] == "concept_sheet/1"
    assert sheet["pick_id"] == passing[0]["id"]
    assert sheet["layout"] == "single"
    assert sheet["skip"] is None
    assert all(r.get("retained") is False for r in sheet["refs"])
    assert "开炉" not in picked["message"] or "不能" in picked["message"]


def test_building_sentence_zero_concept_images(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-tavern", jobs_root=tmp_path, prompt="做间酒馆")
    bundle = json.loads((tmp_path / "s2-tavern" / "input_bundle.json").read_text(encoding="utf-8"))
    result = run_s2(runtime=rt, jobs_root=tmp_path, job_id="s2-tavern", bundle=bundle)
    assert result["status"] == "rejected"
    assert result["candidates"] == []
    concepts = tmp_path / "s2-tavern" / "concepts"
    assert not concepts.exists() or list(concepts.rglob("*.png")) == []
    assert not (tmp_path / "s2-tavern" / "concept_sheet.json").exists()


def test_ortho_skip_writes_proof(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-box", jobs_root=tmp_path, prompt="红盒子", files=_box_files())
    bundle = json.loads((tmp_path / "s2-box" / "input_bundle.json").read_text(encoding="utf-8"))
    result = run_s2(runtime=rt, jobs_root=tmp_path, job_id="s2-box", bundle=bundle)
    assert result["status"] == "skip"
    sheet = json.loads((tmp_path / "s2-box" / "concept_sheet.json").read_text(encoding="utf-8"))
    assert sheet["schema"] == "concept_sheet/1"
    assert sheet["skip"]["reason"] == "ortho_views_present"
    assert not list((tmp_path / "s2-box" / "concepts").rglob("*.png")) if (tmp_path / "s2-box" / "concepts").exists() else True


def test_generate_concept_rejects_ephemeral_id(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-eph", jobs_root=tmp_path, prompt="胡萝卜")
    bundle = json.loads((tmp_path / "s2-eph" / "input_bundle.json").read_text(encoding="utf-8"))
    tools = ConceptTools(runtime=rt, jobs_root=tmp_path, job_id="s2-eph", bundle=bundle)
    tools.style_brief(text="胡萝卜")
    try:
        tools.dispatch("generate_concept", {"mode": "t2i", "n": 1, "user_artifact_ids": ["eph_deadbeef"]})
        raise AssertionError("expected ToolError")
    except ToolError as exc:
        assert "ephemeral" in str(exc)
    try:
        tools.dispatch("generate_concept", {"mode": "t2i", "n": 1, "ephemeral_id": "eph_deadbeef"})
        raise AssertionError("expected ToolError")
    except ToolError as exc:
        assert "ephemeral" in str(exc)
    assert tools.candidates == []
    assert not list((tmp_path / "s2-eph").rglob("cnd_*.png"))


def test_hard_fail_not_pickable(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-fail", jobs_root=tmp_path, prompt="胡萝卜")
    bundle = json.loads((tmp_path / "s2-fail" / "input_bundle.json").read_text(encoding="utf-8"))
    result = run_s2(runtime=rt, jobs_root=tmp_path, job_id="s2-fail", bundle=bundle)
    state_path = tmp_path / "s2-fail" / "s2_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["candidates"][0]["hard_pass"] = False
    state["candidates"][0]["selectable"] = False
    state["candidates"][0]["codes"] = ["EMPTY"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    try:
        pick_concept(jobs_root=tmp_path, job_id="s2-fail", pick_id=state["candidates"][0]["id"])
        raise AssertionError("hard fail was pickable")
    except ValueError as exc:
        assert "硬失败" in str(exc)
    assert not (tmp_path / "s2-fail" / "concept_sheet.json").exists()


def test_refs_retained_false_and_not_on_disk(tmp_path: Path) -> None:
    rt = load_runtime(mode="mock")
    ingest(job_id="s2-refs", jobs_root=tmp_path, prompt="胡萝卜")
    bundle = json.loads((tmp_path / "s2-refs" / "input_bundle.json").read_text(encoding="utf-8"))
    tools = ConceptTools(runtime=rt, jobs_root=tmp_path, job_id="s2-refs", bundle=bundle)
    tools.style_brief(text="胡萝卜")
    tools.search_urls = ["https://example.com/carrot.png"]
    fetched = tools.fetch_image("https://example.com/carrot.png")
    assert fetched["ephemeral_id"].startswith("eph_")
    out = tools.generate_concept(mode="t2i", n=1)
    cand = out["candidates"][0]
    sidecar = json.loads((tmp_path / cand["path"]).with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["refs"]
    assert all(r.get("retained") is False for r in sidecar["refs"])
    assert all(not r.get("path") for r in sidecar["refs"])
    rels = [str(p.relative_to(tmp_path / "s2-refs")).replace("\\", "/") for p in (tmp_path / "s2-refs").rglob("*") if p.is_file()]
    assert not any("eph_" in name or "/research/" in name or name.startswith("search") for name in rels)
    tools.purge_research()
    assert tools.ephemeral.get(fetched["ephemeral_id"]) is None


def test_gate_empty_is_hard_fail() -> None:
    im = Image.new("RGBA", (1024, 1024), (255, 0, 255, 0))
    gate = score_candidate(im, describe={"object": "carrot"}, subject="carrot")
    assert gate["hard_pass"] is False
    assert "EMPTY" in gate["codes"]


def test_explain_codes_and_failed_s2_detail(tmp_path: Path) -> None:
    from svox.concept.gate import explain_codes
    from svox.runtime.providers import ChatResponse

    reasons = explain_codes(
        ["BUSY_BG", "PALETTE_OVERFLOW"],
        {"border_transparent": 0.84, "palette_count": 23},
    )
    assert any("背景不纯" in r and "84%" in r for r in reasons)
    assert any("颜色过多" in r and "23" in r for r in reasons)

    class _NoToolRuntime:
        class _Cfg:
            mode = "prod"

        config = _Cfg()

        def chat(self, role: str, request: object) -> ChatResponse:
            return ChatResponse(text="好的，我先了解一下需求。", tool_calls=[])

    bundle = {
        "bundle_id": "bun_notool",
        "route": "research_then_concept",
        "status": "ready",
        "intent": {"prompt": "一只胡萝卜", "seed": 42},
        "artifacts": [],
    }
    res = run_s2(runtime=_NoToolRuntime(), jobs_root=tmp_path, job_id="s2-notool", bundle=bundle)
    assert res["ok"] is False
    assert res["status"] == "failed"
    assert "未调用生图工具" in (res.get("detail") or "")
    assert "好的，我先了解一下需求" in (res.get("message") or "")
    assert len(res.get("trace") or []) == 1


def test_key_magenta_adaptive_diffusion_bg() -> None:
    from PIL import ImageDraw
    from svox.concept.paint import key_magenta

    # Simulate diffusion magenta background (254, 84, 252) with chunky centered prop
    im = Image.new("RGBA", (512, 512), (254, 84, 252, 255))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((128, 128, 384, 384), radius=32, fill=(214, 154, 92, 255))
    draw.rectangle((236, 84, 276, 140), fill=(72, 92, 80, 255))
    keyed = key_magenta(im)
    gate = score_candidate(keyed, describe={"object": "pumpkin", "flags": [], "viewpoint": "three_quarter"}, subject="pumpkin")
    assert gate["hard_pass"] is True
    assert gate["metrics"]["border_transparent"] >= 0.98
    assert gate["metrics"]["palette_count"] <= 6

    # Also handle slightly darker magenta (199, 47, 160)
    im2 = Image.new("RGBA", (512, 512), (199, 47, 160, 255))
    draw2 = ImageDraw.Draw(im2)
    draw2.rounded_rectangle((128, 128, 384, 384), radius=32, fill=(232, 122, 36, 255))
    keyed2 = key_magenta(im2)
    gate2 = score_candidate(keyed2, describe={"object": "pumpkin", "flags": [], "viewpoint": "three_quarter"}, subject="pumpkin")
    assert gate2["hard_pass"] is True
    assert gate2["metrics"]["border_transparent"] >= 0.98


def test_style_brief_honors_custom_subject_masses_colors(tmp_path: Path) -> None:
    rt = load_runtime()
    bundle = {
        "bundle_id": "bun_pumpkin",
        "route": "research_then_concept",
        "status": "ready",
        "intent": {"prompt": "一个南瓜", "seed": 42},
        "artifacts": [],
    }
    tools = ConceptTools(runtime=rt, jobs_root=tmp_path, job_id="job-pumpkin", bundle=bundle)
    brief = tools.style_brief(
        subject="ribbed orange pumpkin with curved green stem",
        masses=["squat ribbed round gourd", "short curved green stem"],
        colors=["#E87A24", "#C45B12", "#4B7A36", "#355726"],
        category="prop",
    )
    assert "ribbed orange pumpkin" in brief["prompt"]
    assert "squat ribbed round gourd" in brief["prompt"]
    assert "flat straps" not in brief["prompt"]
    assert "#E87A24" in brief["prompt"]
    assert "#8B5A2B" not in brief["prompt"]


def test_key_magenta_removes_enclosed_handle_hole() -> None:
    import numpy as np
    from PIL import ImageDraw
    from svox.concept.paint import key_magenta

    # Basket with a closed arch handle trapping pure magenta inside, plus red berries
    im = Image.new("RGBA", (512, 512), (254, 10, 252, 255))
    draw = ImageDraw.Draw(im)
    # Basket body
    draw.rectangle((140, 260, 372, 400), fill=(188, 136, 62, 255))
    # Closed arch handle (outer ring wood, inner hole magenta)
    draw.rectangle((160, 110, 352, 270), fill=(160, 112, 50, 255))
    draw.rectangle((196, 146, 316, 256), fill=(252, 18, 250, 255))
    # Red & pinkish-red strawberries inside basket (must NOT be keyed!)
    draw.rectangle((180, 265, 240, 315), fill=(221, 73, 65, 255))
    draw.rectangle((260, 265, 320, 315), fill=(210, 95, 115, 255))

    keyed = key_magenta(im)
    arr = np.asarray(keyed)
    # Enclosed handle hole center must be transparent
    assert int(arr[200, 256, 3]) == 0
    # Outer background must be transparent
    assert int(arr[10, 10, 3]) == 0
    # Red and pinkish-red berries must remain opaque
    assert int(arr[290, 210, 3]) == 255
    assert int(arr[290, 290, 3]) == 255
    # Basket wood must remain opaque
    assert int(arr[350, 256, 3]) == 255

