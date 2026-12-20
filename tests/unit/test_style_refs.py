import colorsys
import json
import re
from pathlib import Path

from svox.concept.loop import run_s2
from svox.concept.style_refs import (
    clear_style_refs_cache,
    harmonize_palette,
    load_style_refs,
    retrieve_style_hints,
)
from svox.runtime.providers import ChatResponse


def test_load_and_retrieve_by_zh_en_keywords() -> None:
    clear_style_refs_cache()
    data = load_style_refs()
    assert data.get("schema") == "svox.style_refs.v1"

    for query in ("一篮青菜", "一只南瓜", "木头餐碗", "turnip basket"):
        hints = retrieve_style_hints(query)
        assert 16 <= int(hints["recommended_res"]) <= 48
        assert hints["category"]
        assert hints["style_notes"]
        pals = hints["reference_palettes"]
        assert pals, f"no palette for {query}"
        for pal in pals:
            assert all(re.fullmatch(r"#[0-9A-Fa-f]{6}", c) for c in pal)


def test_missing_style_refs_file_graceful_fallback(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    data = load_style_refs(missing)
    assert data["schema"] == "svox.style_refs.v1"
    hints = retrieve_style_hints("一只南瓜", path=missing)
    assert 16 <= int(hints["recommended_res"]) <= 48
    assert hints["style_notes"]
    assert isinstance(hints["reference_palettes"], list)


def test_harmonize_palette_clamps_neon_without_shifting_hue() -> None:
    neon = (255, 0, 128)  # S = 1.0
    muted = (142, 118, 65)  # S ~= 0.54
    orange = (232, 122, 36)  # #E87A24, S ~= 0.845 (should stay untouched)
    dark = (5, 5, 5)  # V ~= 0.02

    out = harmonize_palette([neon, muted, orange, dark])
    h_in, s_in, _ = colorsys.rgb_to_hsv(*(c / 255.0 for c in neon))
    h_out, s_out, _ = colorsys.rgb_to_hsv(*(c / 255.0 for c in out[0]))
    assert s_out < s_in
    assert s_out <= 0.75
    assert abs(h_out - h_in) < 0.02

    assert out[1] == muted
    assert out[2] == orange

    _, _, v_dark = colorsys.rgb_to_hsv(*(c / 255.0 for c in out[3]))
    assert v_dark >= 0.13


def test_s2_loop_injects_style_hints_without_urls_or_filenames(tmp_path: Path) -> None:
    captured: list[dict] = []

    class _CaptureRuntime:
        class _Cfg:
            mode = "prod"

        config = _Cfg()

        def chat(self, role: str, request: object) -> ChatResponse:
            captured.extend(getattr(request, "messages", []))
            return ChatResponse(text="stop", tool_calls=[])

    bundle = {
        "bundle_id": "bun_hints",
        "route": "research_then_concept",
        "status": "ready",
        "intent": {"prompt": "一篮新鲜的芜青", "seed": 42},
        "artifacts": [],
    }
    res = run_s2(runtime=_CaptureRuntime(), jobs_root=tmp_path, job_id="job-hints", bundle=bundle)
    assert res["recommended_res"] in {16, 20, 24, 28, 32, 40, 48}

    user_msgs = [m for m in captured if m.get("role") == "user"]
    assert user_msgs
    first = json.loads(user_msgs[0]["content"])
    hints = first["style_hints"]
    blob = json.dumps(hints, ensure_ascii=False).lower()
    for forbidden in (".qb", ".vox", ".png", "http://", "https://", "stonehearth"):
        assert forbidden not in blob
