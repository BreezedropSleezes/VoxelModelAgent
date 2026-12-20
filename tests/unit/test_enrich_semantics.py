import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import enrich_case_semantics as ecs  # noqa: E402


def test_load_presets_has_no_plaintext_keys() -> None:
    cfg = ecs.load_presets_config(Path("configs/vlm_semantic.yaml"))
    presets = cfg["presets"]
    assert {"dashscope_qwen", "openai_gpt", "gemini_compat", "anthropic_claude", "ollama_local", "custom"} <= set(presets)
    for info in presets.values():
        assert "api_key" not in info
        assert "api_key_env" in info


def test_build_requests_openai_and_anthropic(tmp_path: Path) -> None:
    img = tmp_path / "sheet.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    payload = {"name_en": "Basket of Turnips", "bbox_xyz": [10, 10, 9]}

    url_oa, hdr_oa, body_oa = ecs.build_openai_request(
        base_url="https://example.com/v1",
        api_key="test-key",
        model="gpt-4o",
        user_payload=payload,
        image_path=img,
        reasoning_effort="medium",
    )
    assert url_oa == "https://example.com/v1/chat/completions"
    assert hdr_oa["Authorization"] == "Bearer test-key"
    assert body_oa["messages"][1]["content"][1]["type"] == "image_url"
    assert body_oa["reasoning_effort"] == "medium"

    url_an, hdr_an, body_an = ecs.build_anthropic_request(
        base_url="https://api.anthropic.com/v1",
        api_key="test-ant",
        model="claude-sonnet-4-20250514",
        user_payload=payload,
        image_path=img,
        reasoning_effort="medium",
    )
    assert url_an == "https://api.anthropic.com/v1/messages"
    assert hdr_an["x-api-key"] == "test-ant"
    assert body_an["messages"][0]["content"][0]["type"] == "image"
    assert body_an["thinking"] == {"type": "enabled", "budget_tokens": 2048}


def test_diff_reports_generates_markdown(tmp_path: Path) -> None:
    r1 = tmp_path / "m1.json"
    r2 = tmp_path / "m2.json"
    r1.write_text(
        json.dumps(
            {
                "preset": "p1",
                "model": "model-a",
                "items": [{"id": "food:turnip_basket", "ok": True, "latency_ms": 800, "result": {"summary_zh": "木篮子装芜青"}}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    r2.write_text(
        json.dumps(
            {
                "preset": "p2",
                "model": "model-b",
                "items": [{"id": "food:turnip_basket", "ok": True, "latency_ms": 1200, "result": {"summary_zh": "带提手编织木篮装着带绿叶紫芜青"}}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_md = ecs.diff_reports([r1, r2], tmp_path / "compare.md")
    text = out_md.read_text(encoding="utf-8")
    assert "model-a" in text and "model-b" in text
    assert "带提手编织木篮装着带绿叶紫芜青" in text
