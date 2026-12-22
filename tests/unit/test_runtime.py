import json
import os
from pathlib import Path

import pytest

from svox.runtime import ChatRequest, ImageGenRequest, MissingSecretError, load_runtime


def test_mock_chat_and_paint_log() -> None:
    rt = load_runtime(mode="mock")
    chat = rt.chat(
        "planner",
        ChatRequest(
            messages=[{"role": "user", "content": "hi"}],
            script=[{"type": "tool", "name": "web_search", "arguments": {"q": "carrot"}}],
        ),
    )
    assert chat.tool_calls and chat.tool_calls[0].name == "web_search"
    img = rt.paint("painter", ImageGenRequest(prompt="carrot", seed=1))
    assert img.png[:8] == b"\x89PNG\r\n\x1a\n"
    assert img.seed == 1
    hits = rt.search("carrot")
    assert hits == []
    assert len(rt.log.entries) >= 3
    assert all(e.input_hash for e in rt.log.entries)
    assert all("KEY" not in (e.error or "") for e in rt.log.entries)


def test_prod_missing_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rt = load_runtime(mode="mock")  # load yaml
    rt = load_runtime(mode="prod")
    with pytest.raises(MissingSecretError) as exc:
        rt.chat("planner", ChatRequest(messages=[{"role": "user", "content": "x"}]))
    assert "OPENAI_API_KEY" in str(exc.value)


def test_prod_openai_http_is_wired(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    calls: list[dict] = []

    def fake(method, url, *, headers, body=None, timeout=30):
        calls.append({"method": method, "url": url, "body": body})
        return 200, {"output_text": "hi", "output": []}

    monkeypatch.setattr("svox.runtime.http.json_request", fake)
    rt = load_runtime(mode="prod")
    resp = rt.chat("planner", ChatRequest(messages=[{"role": "user", "content": "x"}]))
    assert resp.text == "hi"
    assert calls and "/responses" in calls[0]["url"]
    dumped = json.dumps(calls)
    assert "sk-test-not-real" not in dumped


def test_recraft_payload_has_no_negative_or_style_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import json as json_mod

    monkeypatch.setenv("RECRAFT_API_TOKEN", "rc-test")
    captured: dict = {}

    def fake(method, url, *, headers, body=None, timeout=30):
        captured["url"] = url
        captured["body"] = body
        blob = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        return 200, {"data": [{"b64_json": blob}]}

    monkeypatch.setattr("svox.runtime.http.json_request", fake)
    rt = load_runtime(mode="prod")
    rt.paint(
        "painter",
        ImageGenRequest(
            prompt="carrot\nAvoid: photograph",
            seed=3,
            colors=[(224, 122, 47)],
            background=(255, 0, 255),
        ),
    )
    body = captured["body"]
    assert "/raster" in captured["url"]
    assert "negative_prompt" not in body
    assert "style_id" not in body
    assert "style_reference_urls" not in body
    assert body["controls"]["background_color"]["rgb"] == [255, 0, 255]
    assert "rc-test" not in json_mod.dumps(body)


def test_fal_mesh_payload_is_data_uri_not_style_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAL_KEY", "fal-test")
    captured: dict = {}

    def fake(method, url, *, headers, body=None, timeout=30):
        captured["url"] = url
        captured["body"] = body
        return 200, {"model_glb": {"url": "https://example.com/mesh.glb"}}

    def fake_bytes(url, *, timeout=60, headers=None):
        return b"glb-bytes"

    monkeypatch.setattr("svox.runtime.http.json_request", fake)
    monkeypatch.setattr("svox.runtime.http.fetch_bytes", fake_bytes)
    rt = load_runtime(mode="prod")
    from svox.runtime import Mesh3DRequest

    result = rt.mesh("ortho_mesh", Mesh3DRequest(image_png=b"\x89PNG", seed=2))
    assert result.glb == b"glb-bytes"
    body = json.dumps(captured["body"])
    assert "style_reference" not in body
    assert "data:image/png;base64," in captured["body"]["image_url"]
    assert captured["body"]["seed"] == 2


def test_unknown_role() -> None:
    rt = load_runtime(mode="mock")
    with pytest.raises(Exception):
        rt.chat("not_a_role", ChatRequest(messages=[]))


def test_default_mode_is_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HEARTHVOX_MODELS", raising=False)
    rt = load_runtime()
    assert rt.config.mode == "mock"
    assert "planner" in rt.config.roles
    assert os.environ.get("OPENAI_API_KEY") or True


def test_cn_profile_dashscope_chat_wan_and_tokenhub(monkeypatch: pytest.MonkeyPatch) -> None:
    from svox.runtime import Mesh3DRequest

    monkeypatch.setenv("HEARTHVOX_MODELS_PROFILE", "cn")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "ds-test-key")
    monkeypatch.setenv("TENCENT_TOKENHUB_API_KEY", "th-test-key")
    monkeypatch.setattr("svox.runtime.http.time.sleep", lambda _s: None)

    calls: list[dict] = []

    def fake_json(method, url, *, headers, body=None, timeout=30):
        calls.append({"method": method, "url": url, "body": body})
        if url.endswith("/chat/completions"):
            return 200, {
                "choices": [
                    {
                        "message": {
                            "content": "ok",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "style_brief", "arguments": '{"text":"carrot"}'},
                                }
                            ],
                        }
                    }
                ]
            }
        if "multimodal-generation/generation" in url:
            return 200, {
                "output": {
                    "choices": [
                        {
                            "message": {
                                "content": [{"type": "image", "image": "https://example.com/wan.png"}]
                            }
                        }
                    ]
                }
            }
        if url.endswith("/v1/api/3d/submit"):
            return 200, {"id": "job-3d-1", "status": "queued"}
        if url.endswith("/v1/api/3d/query"):
            return 200, {
                "id": "job-3d-1",
                "status": "completed",
                "data": [
                    {"type": "obj", "url": "https://example.com/a.obj"},
                    {"type": "glb", "url": "https://example.com/a.glb"},
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    def fake_bytes(url, *, timeout=60, headers=None):
        if url.endswith(".png"):
            return b"\x89PNG\r\n\x1a\n"
        if url.endswith(".glb"):
            return b"glTF-cn"
        raise AssertionError(f"unexpected fetch url: {url}")

    monkeypatch.setattr("svox.runtime.http.json_request", fake_json)
    monkeypatch.setattr("svox.runtime.http.fetch_bytes", fake_bytes)

    rt = load_runtime(mode="prod")
    assert rt.config.path.name == "models.cn.yaml"

    chat = rt.chat(
        "planner",
        ChatRequest(
            messages=[{"role": "user", "content": "胡萝卜"}],
            tools=[{"name": "style_brief", "description": "brief", "parameters": {"type": "object"}}],
            images=[b"\x89PNG"],
        ),
    )
    assert chat.text == "ok"
    assert chat.tool_calls and chat.tool_calls[0].name == "style_brief"
    assert chat.tool_calls[0].arguments == {"text": "carrot"}

    img = rt.paint(
        "painter",
        ImageGenRequest(
            prompt="carrot\nAvoid: photograph",
            seed=7,
            colors=[(230, 110, 40), (50, 140, 55), (120, 70, 30)],
            background=(255, 0, 255),
        ),
    )
    assert img.png.startswith(b"\x89PNG")
    wan_call = next(c for c in calls if "multimodal-generation/generation" in c["url"])
    wan_params = wan_call["body"]["parameters"]
    assert "negative_prompt" not in wan_params
    assert wan_params["size"] == "1024*1024"
    palette = wan_params["color_palette"]
    assert len(palette) == 3
    total_pct = sum(float(item["ratio"].rstrip("%")) for item in palette)
    assert abs(total_pct - 100.0) < 1e-6

    mesh = rt.mesh("ortho_mesh", Mesh3DRequest(image_png=b"\x89PNG", seed=9))
    assert mesh.glb == b"glTF-cn"
    submit_call = next(c for c in calls if c["url"].endswith("/v1/api/3d/submit"))
    assert "style_reference" not in json.dumps(submit_call["body"])
    assert "data:image" not in submit_call["body"]["image_base64"]
    assert rt.segment("segment", b"raw-png") == b"raw-png"
    assert "ds-test-key" not in json.dumps(calls)
    assert "th-test-key" not in json.dumps(calls)


def test_cn_profile_missing_tokenhub_key_names_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from svox.concept.paint import mock_concept_png
    from svox.ortho.pipeline import run_s3

    monkeypatch.setenv("HEARTHVOX_MODELS_PROFILE", "cn")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "ds-test")
    monkeypatch.delenv("TENCENT_TOKENHUB_API_KEY", raising=False)
    png = mock_concept_png(1, subject="carrot")
    img_path = tmp_path / "cn-miss" / "concept.png"
    img_path.parent.mkdir(parents=True)
    img_path.write_bytes(png)
    sheet = {"schema": "concept_sheet/1", "pick_id": "cnd_1", "image_path": "cn-miss/concept.png"}
    bundle = {"route": "research_then_concept", "status": "ready", "intent": {"prompt": "胡萝卜", "seed": 1}, "artifacts": []}
    (tmp_path / "cn-miss" / "input_bundle.json").write_text(json.dumps(bundle), encoding="utf-8")

    rt = load_runtime(mode="prod")
    res = run_s3(runtime=rt, jobs_root=tmp_path, job_id="cn-miss", bundle=bundle, concept_sheet=sheet)
    assert res["status"] == "thickness_unknown"
    assert res["missing"] == ["TENCENT_TOKENHUB_API_KEY"]
    assert "TENCENT_TOKENHUB_API_KEY" in (res["message"] or "")


def test_cn_local_painter_profile_splits_prompt_and_uses_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    monkeypatch.setenv("HEARTHVOX_MODELS_PROFILE", "cn_local_painter")
    monkeypatch.setenv("LOCAL_PAINTER_URL", "http://192.168.1.42:8788")
    captured: dict = {}

    def fake_json(method, url, *, headers, body=None, timeout=30):
        captured["method"] = method
        captured["url"] = url
        captured["body"] = body
        captured["timeout"] = timeout
        blob = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii")
        return 200, {"png_base64": blob, "model_id": "sdxl-svox-lora-v1", "seed": 11}

    monkeypatch.setattr("svox.runtime.http.json_request", fake_json)
    rt = load_runtime(mode="prod")
    assert rt.config.path.name == "models.cn_local_painter.yaml"
    res = rt.paint(
        "painter",
        ImageGenRequest(
            prompt="A very long wan prompt...\nAvoid: photorealistic, white border",
            negative_prompt="photorealistic, white border, pedestal",
            subject="ribbed orange pumpkin with curved green stem",
            seed=11,
            size="1024x1024",
        ),
    )
    assert res.png.startswith(b"\x89PNG")
    assert res.model_id == "sdxl-svox-lora-v1"
    assert captured["url"] == "http://192.168.1.42:8788/v1/paint"
    assert captured["timeout"] == 180
    body = captured["body"]
    assert body["prompt"].startswith("svox_prop, a single ribbed orange pumpkin with curved green stem")
    assert "Avoid:" not in body["prompt"]
    assert len(body["prompt"].split()) <= 60
    assert body["negative_prompt"] == "photorealistic, white border, pedestal"
    assert body["seed"] == 11
    assert body["width"] == 1024 and body["height"] == 1024
    assert body["steps"] == 24
    assert body["lora_scale"] == 0.85


def test_settings_check_connectivity_probes_local_painter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from svox.runtime.settings import check_connectivity, save_settings

    # Ensure save_settings()'s direct os.environ mutations are rolled back on teardown
    for var in (
        "HEARTHVOX_MODELS",
        "HEARTHVOX_MODELS_PROFILE",
        "DASHSCOPE_API_KEY",
        "TENCENT_TOKENHUB_API_KEY",
        "LOCAL_PAINTER_URL",
    ):
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var, raising=False)

    save_settings(
        tmp_path,
        {
            "mode": "prod",
            "profile": "cn_local_painter",
            "secrets": {
                "DASHSCOPE_API_KEY": "ds-test",
                "TENCENT_TOKENHUB_API_KEY": "th-test",
            },
            "hosts": {"LOCAL_PAINTER_URL": "http://192.168.1.42:8788"},
        },
    )
    probed: list[str] = []

    def fake_probe(method, url, *, headers, body=None, timeout=10.0):
        probed.append(url)
        return 200, '{"ok": true}'

    monkeypatch.setattr("svox.runtime.settings._http_probe", fake_probe)
    result = check_connectivity(tmp_path)
    assert result["ok"] is True
    assert result["profile"] == "cn_local_painter"
    assert any(u == "http://192.168.1.42:8788/health" for u in probed)
    assert any(c["key"] == "LOCAL_PAINTER_URL" and c["ok"] for c in result["checks"])

