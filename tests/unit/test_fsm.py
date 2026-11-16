import json
from pathlib import Path

import pytest

from svox.revise import classify_revision
from svox.runtime import load_runtime
from svox.workshop import handle_ingest, handle_s2_pick, handle_s2_run, handle_s3_run


def test_classify_revision_keywords_and_no_paint() -> None:
    rt = load_runtime(mode="mock")
    assert classify_revision("叶子再长一点", rt)["target"] == "s4_op"
    assert classify_revision("缺了一瓣叶子", rt)["target"] == "s3_retry"
    assert classify_revision("这根本不是胡萝卜", rt)["target"] == "s2_retry"
    assert classify_revision("改成酒馆", rt)["target"] == "reject"
    assert not any(e.role == "painter" for e in rt.log.entries)


def test_s2_prod_missing_keys_stop_at_gate_a(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("RECRAFT_API_TOKEN", raising=False)
    ingested = handle_ingest(jobs_root=tmp_path, payload={"text": "一只带绿叶的胡萝卜", "id": "miss-s2"})
    assert ingested["fsm"]["state"] == "s2"
    rt = load_runtime(mode="prod")
    result = handle_s2_run(jobs_root=tmp_path, job_id="miss-s2", runtime=rt)
    assert result["ok"] is False
    missing = result["fsm"]["missing"]
    assert "OPENAI_API_KEY" in missing
    assert "RECRAFT_API_TOKEN" in missing
    assert result["fsm"]["state"] == "blocked"
    assert result["fsm"]["stop_at"] == "gate_a"
    assert "OPENAI_API_KEY" in (result["message"] or "")
    concepts = tmp_path / "miss-s2" / "concepts"
    assert not concepts.exists() or not list(concepts.rglob("*.png"))


def test_s3_prod_missing_fal_stop_at_gate_b(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("RECRAFT_API_TOKEN", "rc-test")
    monkeypatch.delenv("FAL_KEY", raising=False)
    handle_ingest(jobs_root=tmp_path, payload={"text": "一只带绿叶的胡萝卜", "id": "miss-fal", "seed": 3})
    mock = load_runtime(mode="mock")
    ran = handle_s2_run(jobs_root=tmp_path, job_id="miss-fal", runtime=mock)
    passing = [c for c in ran["candidates"] if c.get("hard_pass")]
    assert passing
    handle_s2_pick(jobs_root=tmp_path, job_id="miss-fal", pick_id=passing[0]["id"])
    prod = load_runtime(mode="prod")
    result = handle_s3_run(jobs_root=tmp_path, job_id="miss-fal", runtime=prod)
    assert result["ok"] is False
    assert result["status"] == "thickness_unknown"
    assert "FAL_KEY" in result["fsm"]["missing"]
    assert result["fsm"]["state"] == "blocked"
    assert result["fsm"]["stop_at"] == "gate_b"
    assert "FAL_KEY" in (result["message"] or "")
    fsm = json.loads((tmp_path / "miss-fal" / "fsm.json").read_text(encoding="utf-8"))
    assert fsm["state"] == "blocked"
