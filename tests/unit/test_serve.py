import base64
import hashlib
import json
import struct
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from svox.serve import decode_image_payload, repo_root, serve_in_thread


def _data_url(path: Path) -> str:
    blob = path.read_bytes()
    return "data:image/png;base64," + base64.b64encode(blob).decode("ascii")


def _post_json(base: str, path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            raise exc from None
        data.setdefault("ok", False)
        data.setdefault("_status", exc.code)
        return data


def test_decode_data_url() -> None:
    raw = decode_image_payload("data:image/png;base64,AQID")
    assert raw == bytes([1, 2, 3])


def test_chat_text_only_ingest_does_not_generate(tmp_path: Path) -> None:
    root = repo_root()
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        data = _post_json(base, "/api/ingest", {"text": "一只带绿叶的胡萝卜", "id": "chat-carrot"})
        assert data["ok"] is True
        assert data["route"] == "research_then_concept"
        assert data["can_forge"] is False
        assert data["fsm"]["state"] == "s2"
        assert "概念图" in (data["message"] or "")
        assert not (tmp_path / "chat-carrot" / "chat-carrot.glb").exists()
        assert not (tmp_path / "chat-carrot" / "chat-carrot.vox").exists()
        bundle_path = tmp_path / "chat-carrot" / "input_bundle.json"
        assert bundle_path.is_file()
        forge = _post_json(base, "/api/generate", {"id": "chat-carrot"})
        assert forge["ok"] is False
        assert "概念图" in (forge.get("error") or "")
        assert "carrot" not in (forge.get("theme") or "")
    finally:
        httpd.shutdown()


def test_qb_upload_rejected(tmp_path: Path) -> None:
    root = repo_root()
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        qb = struct.pack("<6I", 0x0101, 0, 1, 0, 0, 1) + b"\x03box" + b"\x00" * 16
        data = _post_json(
            base,
            "/api/ingest",
            {
                "text": "用这个官方模型",
                "id": "bad-qb",
                "files": [
                    {
                        "filename": "stonehearth.qb",
                        "data": base64.b64encode(qb).decode("ascii"),
                    }
                ],
            },
        )
        assert data["ok"] is False
        assert data["route"] == "rejected"
        assert (data.get("bundle") or {}).get("rejection", {}).get("code") == "COPYRIGHT_ASSET"
        assert not (tmp_path / "bad-qb" / "bad-qb.glb").exists()
    finally:
        httpd.shutdown()


def test_workshop_generate_requires_gate_c(tmp_path: Path) -> None:
    root = repo_root()
    box = root / "refs" / "examples" / "box"
    if not (box / "front.png").is_file():
        pytest.skip("example box views missing")

    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/api/health") as res:
            health = json.loads(res.read().decode("utf-8"))
        assert health["ok"] is True

        ingested = _post_json(
            base,
            "/api/ingest",
            {
                "text": "red box",
                "seed": 1,
                "id": "web-box",
                "front": _data_url(box / "front.png"),
                "side": _data_url(box / "side.png"),
                "top": _data_url(box / "top.png"),
            },
        )
        assert ingested["ok"] is True
        assert ingested["route"] == "p1_ortho"
        assert ingested["can_confirm_c"] is True
        assert ingested["can_forge"] is False
        assert ingested["fsm"]["state"] == "s3"
        assert not (tmp_path / "web-box" / "web-box.glb").exists()

        blocked = _post_json(base, "/api/generate", {"id": "web-box"})
        assert blocked["ok"] is False
        assert "过门" in (blocked.get("error") or "") or "确认" in (blocked.get("error") or "")

        gated = _post_json(base, "/api/gate", {"id": "web-box"})
        assert gated["ok"] is True
        assert gated["can_forge"] is True

        data = _post_json(base, "/api/generate", {"id": "web-box"})
        assert data["ok"] is True
        assert data["filled"] == 480
        assert data.get("backend") == "image_p1"
        assert data.get("generator_backend") == "image_p1"
        assert data["fsm"]["state"] in {"gate_d", "done"}
        assert data["gate_d"]["pass"] is True
        assert (tmp_path / "web-box" / "web-box.qb").is_file()
        with urllib.request.urlopen(base + data["glb"]) as res:
            glb = res.read()
        assert glb[:4] == b"glTF"
    finally:
        httpd.shutdown()


def test_multipart_text_ingest(tmp_path: Path) -> None:
    root = repo_root()
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        boundary = "----svoxTestBoundary"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="prompt"\r\n\r\n'
            "一只胡萝卜\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="id"\r\n\r\n'
            "mp-carrot\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/ingest",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req) as res:
            data = json.loads(res.read().decode("utf-8"))
        assert data["route"] == "research_then_concept"
        assert data["can_forge"] is False
        assert not (tmp_path / "mp-carrot" / "mp-carrot.glb").exists()
    finally:
        httpd.shutdown()


def test_s2_pick_via_http(tmp_path: Path) -> None:
    root = repo_root()
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/api/health") as res:
            health = json.loads(res.read().decode("utf-8"))
        assert health.get("s2") is True
        assert health.get("s3") is True
        assert health.get("fsm") is True
        ingested = _post_json(base, "/api/ingest", {"text": "一只带绿叶的胡萝卜", "id": "http-carrot", "seed": 11})
        assert ingested["route"] == "research_then_concept"
        assert ingested["fsm"]["state"] == "s2"
        too_soon = _post_json(base, "/api/turn", {"id": "http-carrot", "prompt": "叶子再长"})
        assert too_soon["ok"] is False
        ran = _post_json(base, "/api/s2/run", {"id": "http-carrot"})
        assert ran["status"] == "wait_pick"
        assert ran.get("can_forge") is False
        assert ran["fsm"]["state"] == "gate_b"
        passing = [c for c in ran["candidates"] if c.get("hard_pass")]
        assert passing
        picked = _post_json(base, "/api/s2/pick", {"id": "http-carrot", "pick_id": passing[0]["id"]})
        assert picked["ok"] is True
        assert picked["can_forge"] is False
        assert "外观锁了" in (picked.get("message") or "")
        sheet = json.loads((tmp_path / "http-carrot" / "concept_sheet.json").read_text(encoding="utf-8"))
        assert sheet["schema"] == "concept_sheet/1"
        forge = _post_json(base, "/api/generate", {"id": "http-carrot"})
        assert forge["ok"] is False
        s3 = _post_json(base, "/api/s3/run", {"id": "http-carrot"})
        assert s3.get("ready_for_image_p1") is True
        assert s3.get("can_forge") is False
        assert s3.get("used_fal") is False
        assert s3["fsm"]["state"] == "gate_c"
        front = (tmp_path / "http-carrot" / "s3" / "front.png").read_bytes()
        concept = (tmp_path / sheet["image_path"]).read_bytes()
        assert hashlib.sha256(front).hexdigest() != hashlib.sha256(concept).hexdigest()
        blocked = _post_json(base, "/api/generate", {"id": "http-carrot"})
        assert blocked["ok"] is False
        gated = _post_json(base, "/api/gate", {"id": "http-carrot"})
        assert gated.get("can_forge") is True
        forged = _post_json(base, "/api/generate", {"id": "http-carrot"})
        assert forged["ok"] is True
        assert forged.get("backend") == "image_p1"
        assert forged.get("generator_backend") == "image_p1"
        assert forged["fsm"]["state"] in {"gate_d", "done"}
        assert forged["gate_d"]["pass"] is True
        assert (tmp_path / "http-carrot" / "http-carrot.qb").is_file()
        with urllib.request.urlopen(base + forged["qb"]) as res:
            qb = res.read()
        assert len(qb) > 16
        leaf = _post_json(base, "/api/turn", {"id": "http-carrot", "prompt": "叶子再长"})
        assert leaf["ok"] is True
        assert (leaf.get("revision") or {})["target"] == "s4_op"
        assert leaf.get("generator_backend") == "image_p1"
        leaflet = _post_json(base, "/api/turn", {"id": "http-carrot", "prompt": "缺了一瓣叶子"})
        assert (leaflet.get("revision") or {})["target"] == "s3_retry"
        assert leaflet.get("can_forge") is False
        assert leaflet["fsm"]["state"] == "gate_c"
        gated2 = _post_json(base, "/api/gate", {"id": "http-carrot"})
        assert gated2.get("can_forge") is True
        _post_json(base, "/api/generate", {"id": "http-carrot"})
        old_pngs = list((tmp_path / "http-carrot" / "concepts").rglob("*.png"))
        assert old_pngs
        wrong = _post_json(base, "/api/turn", {"id": "http-carrot", "prompt": "这根本不是胡萝卜"})
        assert (wrong.get("revision") or {})["target"] == "s2_retry"
        assert wrong.get("can_forge") is False
        assert wrong["fsm"]["state"] == "gate_b"
        assert all(p.is_file() for p in old_pngs)
        tavern = _post_json(base, "/api/ingest", {"text": "做间酒馆", "id": "http-tavern"})
        assert tavern["route"] == "rejected"
        s2 = _post_json(base, "/api/s2/run", {"id": "http-tavern"})
        assert s2.get("status") == "rejected" or s2.get("ok") is False
        assert not list((tmp_path / "http-tavern" / "concepts").rglob("*.png")) if (tmp_path / "http-tavern" / "concepts").exists() else True
    finally:
        httpd.shutdown()


def test_generate_rejects_raw_slot_payload(tmp_path: Path) -> None:
    root = repo_root()
    box = root / "refs" / "examples" / "box"
    if not (box / "front.png").is_file():
        pytest.skip("example box views missing")
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        data = _post_json(
            base,
            "/api/generate",
            {
                "id": "skip-ingest",
                "front": _data_url(box / "front.png"),
                "side": _data_url(box / "side.png"),
                "top": _data_url(box / "top.png"),
            },
        )
        assert data["ok"] is False
        assert "收件" in (data.get("error") or "") or "过门" in (data.get("error") or "")
        assert not (tmp_path / "skip-ingest" / "skip-ingest.glb").exists()
    finally:
        httpd.shutdown()


def test_config_api_masks_secrets_and_blocks_job_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HEARTHVOX_MODELS", "mock")
    monkeypatch.delenv("HEARTHVOX_MODELS_PROFILE", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("TENCENT_TOKENHUB_API_KEY", raising=False)
    root = repo_root()
    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path,
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/api/config") as res:
            before = json.loads(res.read().decode("utf-8"))
        assert before["ok"] is True
        assert before["needs_setup"] is True

        saved = _post_json(
            base,
            "/api/config",
            {
                "mode": "prod",
                "profile": "cn",
                "secrets": {
                    "DASHSCOPE_API_KEY": "sk-secret-dashscope-9999",
                    "TENCENT_TOKENHUB_API_KEY": "th-secret-tokenhub-8888",
                },
            },
        )
        assert saved["ok"] is True
        assert saved["mode"] == "prod"
        assert saved["profile"] == "cn"
        assert saved["ready"] is True
        assert saved["missing"] == []
        dumped = json.dumps(saved)
        assert "sk-secret-dashscope-9999" not in dumped
        assert "th-secret-tokenhub-8888" not in dumped
        assert saved["keys"]["DASHSCOPE_API_KEY"]["configured"] is True

        # Saved config file must never be downloadable via /jobs/
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/jobs/.runtime-config.json")
        assert exc.value.code == 404

        monkeypatch.setattr(
            "svox.runtime.settings._http_probe",
            lambda method, url, *, headers, body=None, timeout=10.0: (200, "{}"),
        )
        checked = _post_json(base, "/api/config/check", {})
        assert checked["ok"] is True
        assert len(checked["checks"]) == 2
        assert all(c["ok"] for c in checked["checks"])
    finally:
        httpd.shutdown()


def test_case_library_browser_api_and_traversal_guard(tmp_path: Path) -> None:
    root = repo_root()
    lib = tmp_path / "case_library"
    item_dir = lib / "cases" / "entities" / "food" / "turnip_basket"
    item_dir.mkdir(parents=True)
    (item_dir / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    rec = {
        "schema": "svox.case.v1",
        "id": "entities:food:turnip_basket",
        "case_id": "turnip_basket",
        "domain": "entities",
        "category": "food",
        "has_icon": True,
        "files": {"dir": "cases/entities/food/turnip_basket", "preview_png": "cases/entities/food/turnip_basket/preview.png"},
        "geometry": {"bbox_xyz": [10, 10, 9], "recommended_res": 16},
        "style": {"color_count": 6, "palette_hex": ["#8E7641"], "style_tags": ["chunky"]},
        "semantics": {"name_en": "Basket of Turnips", "summary_zh": "装着芜青的木篮子", "keywords": ["芜青", "篮子"]},
    }
    (lib / "index.jsonl").write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")

    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        jobs_root=tmp_path / "jobs",
        web_root=root / "web-preview",
        examples_root=root / "refs" / "examples",
        case_library_root=lib,
    )
    try:
        port = httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/cases") as res:
            html = res.read().decode("utf-8")
        assert "CASE LIBRARY" in html

        with urllib.request.urlopen(base + "/api/cases?q=%E8%8A%9C%E9%9D%92&enriched=1") as res:
            data = json.loads(res.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["stats"]["matched"] == 1
        assert data["items"][0]["id"] == "entities:food:turnip_basket"

        with urllib.request.urlopen(base + "/api/cases/entities%3Afood%3Aturnip_basket") as res:
            detail = json.loads(res.read().decode("utf-8"))
        assert detail["item"]["semantics"]["summary_zh"] == "装着芜青的木篮子"

        with urllib.request.urlopen(base + "/case-files/cases/entities/food/turnip_basket/preview.png") as res:
            assert res.read().startswith(b"\x89PNG")

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/case-files/../../configs/models.yaml")
        assert exc.value.code == 404
    finally:
        httpd.shutdown()
