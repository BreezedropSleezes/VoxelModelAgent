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


def test_system_prompt_has_hair_tint_mask_note() -> None:
    assert "humans_hair" in ecs.SYSTEM_PROMPT
    assert "tint mask" in ecs.SYSTEM_PROMPT.lower()


def test_concurrent_workers_and_incremental_persist(tmp_path: Path, monkeypatch) -> None:
    lib = tmp_path / "lib"
    idx_path = lib / "index.jsonl"
    recs = []
    for i, cat in enumerate(("food", "humans_hair", "plants")):
        rel_dir = f"cases/entities/{cat}/item_{i}"
        case_dir = lib / rel_dir
        case_dir.mkdir(parents=True, exist_ok=True)
        rec = {
            "id": f"entities:{cat}:item_{i}",
            "case_id": f"item_{i}",
            "domain": "entities",
            "category": cat,
            "has_icon": False,
            "files": {"dir": rel_dir, "model_qb": f"{rel_dir}/model.qb"},
            "geometry": {"bbox_xyz": [10, 10, 10], "matrix_names": []},
            "style": {"palette_hex": ["#8E7641"], "style_tags": ["low_poly_voxel"]},
            "semantics": {"name_en": f"Item {i}", "desc_en": None, "material_tags": [], "summary_zh": None, "keywords": []},
        }
        (case_dir / "meta.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        recs.append(rec)
    idx_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8")

    seen_notes: dict[str, bool] = {}

    def _fake_vlm(*, endpoint, user_payload, image_path):
        del endpoint, image_path
        cat = user_payload["category"]
        seen_notes[cat] = "color_note" in user_payload
        return {
            "summary_zh": f"测试描述-{cat}",
            "summary_en": f"test-{cat}",
            "parts": ["chunky body"],
            "keywords": [cat],
            "style_tags": ["chunky"],
        }

    monkeypatch.setattr(ecs, "_call_vlm", _fake_vlm)
    report_out = tmp_path / "rep.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "enrich_case_semantics.py",
            "--library",
            str(lib),
            "--base-url",
            "https://example.com/v1",
            "--model",
            "mock-vlm",
            "--api-key",
            "sk-dummy",
            "--workers",
            "3",
            "--flush-every",
            "1",
            "--report-out",
            str(report_out),
        ],
    )
    assert ecs.main() == 0
    assert seen_notes == {"food": False, "humans_hair": True, "plants": False}
    updated_idx = [json.loads(line) for line in idx_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all(r["semantics"]["summary_zh"].startswith("测试描述-") for r in updated_idx)
    rep = json.loads(report_out.read_text(encoding="utf-8"))
    assert rep["ok"] == 3 and rep["failed"] == 0
