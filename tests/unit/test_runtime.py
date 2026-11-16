import json
import os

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
