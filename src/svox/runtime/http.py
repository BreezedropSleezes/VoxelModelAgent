"""Prod HTTP adapters. Tests stay on mock; this module is the only network choke point."""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
from urllib.parse import urlparse

from svox.runtime.config import RoleConfig
from svox.runtime.providers import (
    ChatRequest,
    ChatResponse,
    ImageGenRequest,
    ImageGenResult,
    Mesh3DRequest,
    Mesh3DResult,
    SearchResult,
    ToolCall,
)

OPENAI_DEFAULT = "https://api.openai.com/v1"
DASHSCOPE_COMPAT_DEFAULT = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DASHSCOPE_HOST_DEFAULT = "https://dashscope.aliyuncs.com"
TENCENT_TOKENHUB_DEFAULT = "https://tokenhub.tencentmaas.com"
LOCAL_PAINTER_DEFAULT = "http://127.0.0.1:8788"
RECRAFT_RASTER = "https://external.api.recraft.ai/v1/images/generations/raster"
BRAVE_WEB = "https://api.search.brave.com/res/v1/web/search"
BRAVE_IMAGES = "https://api.search.brave.com/res/v1/images/search"


class HttpError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def json_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    timeout: float = 30,
) -> tuple[int, dict[str, Any]]:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = dict(headers)
    if payload is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=payload, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read()
            status = int(getattr(res, "status", 200) or 200)
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        text = raw.decode("utf-8", "replace")[:800]
        raise HttpError(f"HTTP {exc.code} {urlparse(url).path}: {text}", status=int(exc.code)) from exc
    except urllib.error.URLError as exc:
        raise HttpError(f"network error {urlparse(url).netloc}: {exc.reason}") from exc
    if not raw:
        return status, {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HttpError(f"non-JSON response from {urlparse(url).path}") from exc
    if not isinstance(data, dict):
        raise HttpError(f"unexpected JSON from {urlparse(url).path}")
    return status, data


def _with_retries(fn, *, timeout: float):
    del timeout
    last: Exception | None = None
    for attempt in range(3):
        try:
            return fn()
        except HttpError as exc:
            last = exc
            if exc.status == 429 and attempt < 2:
                time.sleep(0.4 * (2**attempt))
                continue
            raise
    raise last or HttpError("request failed")


def openai_base() -> str:
    return (os.environ.get("OPENAI_BASE_URL") or OPENAI_DEFAULT).rstrip("/")


def dashscope_compat_base() -> str:
    raw = os.environ.get("DASHSCOPE_BASE_URL")
    if raw:
        return raw.rstrip("/")
    host = (os.environ.get("DASHSCOPE_API_HOST") or "").strip().rstrip("/")
    if host:
        return f"{host}/compatible-mode/v1"
    return DASHSCOPE_COMPAT_DEFAULT


def dashscope_api_host() -> str:
    return (os.environ.get("DASHSCOPE_API_HOST") or DASHSCOPE_HOST_DEFAULT).rstrip("/")


def tencent_tokenhub_base() -> str:
    return (os.environ.get("TENCENT_TOKENHUB_BASE_URL") or TENCENT_TOKENHUB_DEFAULT).rstrip("/")


def local_painter_base() -> str:
    return (os.environ.get("LOCAL_PAINTER_URL") or LOCAL_PAINTER_DEFAULT).rstrip("/")


class OpenAIChatProvider:
    def complete(self, role: RoleConfig, request: ChatRequest) -> ChatResponse:
        extra = role.extra or {}
        if role.provider in {"dashscope", "deepseek", "openai_compat"} or extra.get("api") == "chat_completions":
            return _chat_completions_complete(role, request)
        headers = {
            "Authorization": f"Bearer {os.environ.get(role.secret or 'OPENAI_API_KEY') or ''}",
        }
        body: dict[str, Any] = {
            "model": role.model,
            "input": _openai_input(request),
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.get("name"),
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                }
                for t in request.tools
            ]
            body["tool_choice"] = "auto"
        if extra.get("reasoning_effort"):
            body["reasoning"] = {"effort": extra.get("reasoning_effort")}
        if extra.get("verbosity"):
            body["text"] = {"verbosity": extra.get("verbosity")}

        def once() -> ChatResponse:
            _status, data = json_request(
                "POST",
                f"{openai_base()}/responses",
                headers=headers,
                body=body,
                timeout=role.timeout_s,
            )
            return _parse_responses(data)

        return _with_retries(once, timeout=role.timeout_s)


def _openai_input(request: ChatRequest) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for msg in request.messages:
        role = str(msg.get("role") or "user")
        text = msg.get("content")
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        content: list[dict[str, Any]] = [{"type": "input_text" if role != "assistant" else "output_text", "text": text}]
        items.append({"role": role if role in {"user", "assistant", "system"} else "user", "content": content})
    if request.images:
        # Attach compressed images only on the last user turn.
        for i in range(len(items) - 1, -1, -1):
            if items[i].get("role") == "user":
                for png in request.images:
                    b64 = base64.b64encode(png).decode("ascii")
                    items[i]["content"].append(
                        {
                            "type": "input_image",
                            "image_url": f"data:image/png;base64,{b64}",
                            "detail": "low",
                        }
                    )
                break
    return items


def _parse_responses(data: dict[str, Any]) -> ChatResponse:
    tool_calls: list[ToolCall] = []
    texts: list[str] = []
    if data.get("output_text"):
        texts.append(str(data["output_text"]))
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        typ = item.get("type")
        if typ in {"function_call", "tool_call"}:
            args = item.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(str(item.get("name") or ""), args if isinstance(args, dict) else {}))
        elif typ == "message":
            for part in item.get("content") or []:
                if isinstance(part, dict) and part.get("text"):
                    texts.append(str(part["text"]))
                elif isinstance(part, str):
                    texts.append(part)
    return ChatResponse(text="\n".join(texts) or None, tool_calls=tool_calls)


def _chat_completions_base(role: RoleConfig) -> str:
    extra = role.extra or {}
    if extra.get("base_url"):
        return str(extra["base_url"]).rstrip("/")
    if role.provider == "dashscope":
        return dashscope_compat_base()
    if role.provider == "deepseek":
        return (os.environ.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    return openai_base()


def _chat_completions_messages(request: ChatRequest) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for msg in request.messages:
        role = str(msg.get("role") or "user")
        text = msg.get("content")
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        msgs.append({"role": role if role in {"user", "assistant", "system"} else "user", "content": text})
    if request.images:
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") == "user":
                parts: list[dict[str, Any]] = [{"type": "text", "text": str(msgs[i]["content"])}]
                for png in request.images:
                    b64 = base64.b64encode(png).decode("ascii")
                    parts.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{b64}"},
                        }
                    )
                msgs[i]["content"] = parts
                break
    return msgs


def _parse_chat_completions(data: dict[str, Any]) -> ChatResponse:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        return ChatResponse(text=None, tool_calls=[])
    message = choices[0].get("message") or {}
    content = message.get("content")
    text: str | None = None
    if isinstance(content, str):
        text = content or None
    elif isinstance(content, list):
        chunks = [str(p.get("text")) for p in content if isinstance(p, dict) and p.get("text")]
        text = "\n".join(chunks) or None
    tool_calls: list[ToolCall] = []
    for item in message.get("tool_calls") or []:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") or {}
        name = str(fn.get("name") or item.get("name") or "")
        args = fn.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
        if name:
            tool_calls.append(ToolCall(name, args if isinstance(args, dict) else {}))
    return ChatResponse(text=text, tool_calls=tool_calls)


def _chat_completions_complete(role: RoleConfig, request: ChatRequest) -> ChatResponse:
    extra = role.extra or {}
    secret_name = role.secret or ("DASHSCOPE_API_KEY" if role.provider == "dashscope" else "OPENAI_API_KEY")
    headers = {"Authorization": f"Bearer {os.environ.get(secret_name) or ''}"}
    body: dict[str, Any] = {
        "model": role.model,
        "messages": _chat_completions_messages(request),
    }
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.get("name"),
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            }
            for t in request.tools
        ]
        body["tool_choice"] = "auto"
    if "enable_thinking" in extra:
        body["enable_thinking"] = bool(extra["enable_thinking"])

    def once() -> ChatResponse:
        _status, data = json_request(
            "POST",
            f"{_chat_completions_base(role)}/chat/completions",
            headers=headers,
            body=body,
            timeout=role.timeout_s,
        )
        return _parse_chat_completions(data)

    return _with_retries(once, timeout=role.timeout_s)


class ProdImageProvider:
    def generate(self, role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
        if role.provider == "recraft":
            return _recraft_generate(role, request)
        if role.provider == "openai":
            return _openai_image_generate(role, request)
        if role.provider == "dashscope":
            return _dashscope_wan_generate(role, request)
        if role.provider == "local_painter":
            return _local_painter_generate(role, request)
        raise HttpError(f"no image adapter for provider={role.provider}")


def _recraft_generate(role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
    extra = role.extra or {}
    headers = {
        "Authorization": f"Bearer {os.environ.get(role.secret or 'RECRAFT_API_TOKEN') or ''}",
    }
    controls: dict[str, Any] = {
        "background_color": {"rgb": list(request.background or (255, 0, 255))},
    }
    if request.colors:
        controls["colors"] = [{"rgb": [int(c[0]), int(c[1]), int(c[2])]} for c in request.colors[:8]]
    body = {
        "prompt": request.prompt,
        "model": role.model,
        "size": request.size or extra.get("size") or "1024x1024",
        "n": 1,
        "random_seed": int(request.seed),
        "image_format": extra.get("image_format") or "png",
        "response_format": extra.get("response_format") or "b64_json",
        "controls": controls,
    }
    # Recraft V4.1 has no negative_prompt; Avoid: is already in prompt.
    assert "negative_prompt" not in body
    assert "style_id" not in body
    assert "style_reference_urls" not in body

    def once() -> ImageGenResult:
        _status, data = json_request(
            "POST",
            RECRAFT_RASTER,
            headers=headers,
            body=body,
            timeout=role.timeout_s,
        )
        png = _b64_image(data)
        return ImageGenResult(png=png, seed=request.seed, model_id=role.model)

    return _with_retries(once, timeout=role.timeout_s)


def _openai_image_generate(role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
    extra = role.extra or {}
    headers = {
        "Authorization": f"Bearer {os.environ.get(role.secret or 'OPENAI_API_KEY') or ''}",
    }
    body = {
        "model": role.model,
        "prompt": request.prompt,
        "size": request.size or "1024x1024",
        "n": 1,
        "quality": extra.get("quality") or "medium",
        "background": extra.get("background") or "opaque",
        "output_format": "png",
    }

    def once() -> ImageGenResult:
        _status, data = json_request(
            "POST",
            f"{openai_base()}/images/generations",
            headers=headers,
            body=body,
            timeout=role.timeout_s,
        )
        png = _b64_image(data)
        return ImageGenResult(png=png, seed=request.seed, model_id=role.model)

    return _with_retries(once, timeout=role.timeout_s)


def _b64_image(data: dict[str, Any]) -> bytes:
    rows = data.get("data") or data.get("images") or []
    if not rows:
        raise HttpError("image API returned no data")
    item = rows[0] if isinstance(rows[0], dict) else {}
    b64 = item.get("b64_json") or item.get("b64") or item.get("image_b64")
    if not b64:
        raise HttpError("image API missing b64_json")
    return base64.b64decode(b64)


def _wan_color_palette(colors: list[tuple[int, int, int]] | None) -> list[dict[str, str]] | None:
    """wan2.7-image requires 3..10 hex entries whose percentage ratios sum to 100.00%."""
    if not colors:
        return None
    uniq: list[tuple[int, int, int]] = []
    seen: set[tuple[int, int, int]] = set()
    for rgb in colors:
        item = (max(0, min(255, int(rgb[0]))), max(0, min(255, int(rgb[1]))), max(0, min(255, int(rgb[2]))))
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    if len(uniq) < 3:
        return None
    uniq = uniq[:10]
    n = len(uniq)
    base_bp = 10000 // n
    rem_bp = 10000 - base_bp * n
    out: list[dict[str, str]] = []
    for idx, (r, g, b) in enumerate(uniq):
        bp = base_bp + (rem_bp if idx == 0 else 0)
        out.append({"hex": f"#{r:02X}{g:02X}{b:02X}", "ratio": f"{bp / 100:.2f}%"})
    return out


def _dashscope_wan_generate(role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
    extra = role.extra or {}
    headers = {
        "Authorization": f"Bearer {os.environ.get(role.secret or 'DASHSCOPE_API_KEY') or ''}",
    }
    raw_size = str(extra.get("size") or request.size or "1024*1024").replace("x", "*").replace("X", "*")
    params: dict[str, Any] = {
        "size": raw_size,
        "n": 1,
        "seed": int(request.seed),
        "watermark": False,
        "enable_sequential": False,
        "thinking_mode": bool(extra.get("thinking_mode", False)),
    }
    palette = _wan_color_palette(request.colors)
    if palette:
        params["color_palette"] = palette
    body = {
        "model": role.model,
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [{"text": request.prompt}],
                }
            ]
        },
        "parameters": params,
    }
    # wan2.7-image has no negative_prompt; Avoid: is already baked into request.prompt.
    assert "negative_prompt" not in body
    assert "negative_prompt" not in params

    def once() -> ImageGenResult:
        _status, data = json_request(
            "POST",
            f"{dashscope_api_host()}/api/v1/services/aigc/multimodal-generation/generation",
            headers=headers,
            body=body,
            timeout=role.timeout_s,
        )
        url = _wan_image_url(data)
        if not url:
            raise HttpError(f"dashscope {role.model} returned no image url")
        png = fetch_bytes(url, timeout=60)
        return ImageGenResult(png=png, seed=request.seed, model_id=role.model)

    return _with_retries(once, timeout=role.timeout_s)


def _wan_image_url(data: dict[str, Any]) -> str | None:
    output = data.get("output") or {}
    for choice in output.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        msg = choice.get("message") or {}
        for part in msg.get("content") or []:
            if isinstance(part, dict):
                url = part.get("image") or part.get("url")
                if isinstance(url, str) and url.startswith("http"):
                    return url
    for item in output.get("results") or []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            return item["url"]
    return None


_LOCAL_PAINTER_STYLE_SUFFIX = (
    "as one game-prop concept for a stylized voxel village, "
    "three-quarter view, chunky readable voxel volumes, flat local color, "
    "hard edges between color regions, flat solid magenta #FF00FF background, "
    "no shadow, no pedestal, no border"
)


def _split_avoid(prompt: str) -> tuple[str, str]:
    raw = (prompt or "").strip()
    marker = "\nAvoid:"
    if marker in raw:
        pos, neg = raw.split(marker, 1)
        return pos.strip(), neg.strip()
    return raw, ""


def _build_local_painter_prompt(role: RoleConfig, request: ImageGenRequest) -> tuple[str, str]:
    """Build a concise <=60-word SDXL-safe prompt matching the LoRA training caption."""
    extra = role.extra or {}
    trigger = str(extra.get("trigger_word") or "").strip()
    pos_raw, embedded_neg = _split_avoid(request.prompt)
    neg = (request.negative_prompt or embedded_neg or "").strip()
    neg = " ".join(line.strip() for line in neg.splitlines() if line.strip())

    subject = (request.subject or "").strip()
    if subject:
        body = f"a single {subject} {_LOCAL_PAINTER_STYLE_SUFFIX}"
    else:
        body = pos_raw
    if trigger and not body.lower().startswith(trigger.lower()):
        prompt = f"{trigger}, {body}"
    else:
        prompt = body
    return prompt, neg


def _parse_size_wh(size: str | None) -> tuple[int, int]:
    raw = str(size or "1024x1024").lower().replace("*", "x")
    parts = raw.split("x", 1)
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return 1024, 1024


def _local_painter_generate(role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
    extra = role.extra or {}
    prompt, negative_prompt = _build_local_painter_prompt(role, request)
    width, height = _parse_size_wh(request.size or extra.get("size"))
    body: dict[str, Any] = {
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "seed": int(request.seed),
        "width": width,
        "height": height,
        "steps": int(extra.get("steps") or 24),
        "guidance_scale": float(extra.get("guidance_scale") or 7.0),
        "lora_scale": float(extra.get("lora_scale") if extra.get("lora_scale") is not None else 0.85),
    }

    def once() -> ImageGenResult:
        _status, data = json_request(
            "POST",
            f"{local_painter_base()}/v1/paint",
            headers={},
            body=body,
            timeout=role.timeout_s,
        )
        b64 = data.get("png_base64") or data.get("b64_json") or data.get("image_b64")
        if not isinstance(b64, str) or not b64:
            png = _b64_image(data)
        else:
            png = base64.b64decode(b64.split(",", 1)[-1])
        model_id = str(data.get("model_id") or role.model)
        return ImageGenResult(png=png, seed=request.seed, model_id=model_id)

    return _with_retries(once, timeout=role.timeout_s)


class BraveSearchProvider:
    def search(self, role: RoleConfig, query: str, k: int = 6) -> list[SearchResult]:
        token = os.environ.get(role.secret or "BRAVE_API_KEY") or ""
        if not token:
            return []
        headers = {"X-Subscription-Token": token, "Accept": "application/json"}
        k = max(1, min(8, int(k)))
        q = urllib.parse.urlencode({"q": query[:120], "count": str(k), "safesearch": "strict"})
        out: list[SearchResult] = []
        seen: set[str] = set()
        try:
            _s, web = json_request("GET", f"{BRAVE_WEB}?{q}", headers=headers, timeout=role.timeout_s)
            for row in ((web.get("web") or {}).get("results") or [])[:k]:
                url = str(row.get("url") or "")
                if not url.startswith("https://") or url in seen:
                    continue
                seen.add(url)
                host = urlparse(url).hostname or ""
                out.append(
                    SearchResult(
                        title=str(row.get("title") or ""),
                        url=url,
                        snippet=str(row.get("description") or row.get("snippet") or ""),
                        domain=host,
                        image_url=None,
                    )
                )
        except HttpError:
            web = {}
        try:
            _s, images = json_request("GET", f"{BRAVE_IMAGES}?{q}", headers=headers, timeout=role.timeout_s)
            for row in (images.get("results") or [])[:k]:
                image_url = str(row.get("url") or row.get("image_url") or "")
                page = str((row.get("source") or row.get("page") or {}).get("url") if isinstance(row.get("source"), dict) else row.get("page_url") or "")
                url = page if page.startswith("https://") else image_url
                if not image_url.startswith("https://"):
                    continue
                host = urlparse(url or image_url).hostname or ""
                out.append(
                    SearchResult(
                        title=str(row.get("title") or ""),
                        url=url if url.startswith("https://") else image_url,
                        snippet="",
                        domain=host,
                        image_url=image_url,
                    )
                )
        except HttpError:
            pass
        return out[: max(k, 6)]


def fetch_bytes(url: str, *, timeout: float = 60, headers: dict[str, str] | None = None) -> bytes:
    hdrs = {"User-Agent": "HearthVox/0.1"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.read()
    except urllib.error.HTTPError as exc:
        raise HttpError(f"HTTP {exc.code} fetching {urlparse(url).path}", status=int(exc.code)) from exc


def _fal_headers(secret_name: str) -> dict[str, str]:
    return {
        "Authorization": f"Key {os.environ.get(secret_name) or ''}",
        "Content-Type": "application/json",
    }


def fal_run(model_id: str, body: dict[str, Any], *, secret: str, timeout: float) -> dict[str, Any]:
    headers = _fal_headers(secret)
    payload = dict(body)
    try:
        _status, data = json_request(
            "POST",
            f"https://fal.run/{model_id}",
            headers=headers,
            body={**payload, "sync_mode": True},
            timeout=min(timeout, 90),
        )
        if isinstance(data, dict) and data:
            return data
    except HttpError:
        pass
    _status, queued = json_request(
        "POST",
        f"https://queue.fal.run/{model_id}",
        headers=headers,
        body=payload,
        timeout=30,
    )
    req_id = queued.get("request_id")
    status_url = queued.get("status_url") or f"https://queue.fal.run/{model_id}/requests/{req_id}/status"
    resp_url = queued.get("response_url") or f"https://queue.fal.run/{model_id}/requests/{req_id}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        _s, st = json_request("GET", status_url, headers=headers, timeout=30)
        status = str(st.get("status") or "").upper()
        if status in {"COMPLETED", "OK"}:
            _s, out = json_request("GET", resp_url, headers=headers, timeout=60)
            return out
        if status in {"FAILED", "ERROR", "CANCELLED"}:
            raise HttpError(f"fal {model_id} {status}")
        time.sleep(2.0)
    raise HttpError(f"fal {model_id} timeout", status=504)


def _first_url(obj: Any) -> str | None:
    if isinstance(obj, str) and obj.startswith("https://"):
        return obj
    if isinstance(obj, dict):
        for key in ("url", "glb_url", "model_glb", "model_mesh", "mesh", "file"):
            if key in obj:
                found = _first_url(obj[key])
                if found:
                    return found
        for val in obj.values():
            found = _first_url(val)
            if found:
                return found
    if isinstance(obj, list):
        for item in obj:
            found = _first_url(item)
            if found:
                return found
    return None


def _png_data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


class FalSegmentProvider:
    def segment(self, role: RoleConfig, png: bytes) -> bytes:
        if role.provider == "local":
            return png
        data = fal_run(
            role.model,
            {
                "image_url": _png_data_uri(png),
                "model": "General Use (Light)",
                "operating_resolution": "1024x1024",
                "output_mask": True,
                "output_format": "png",
            },
            secret=role.secret or "FAL_KEY",
            timeout=role.timeout_s,
        )
        url = _first_url(data)
        if url:
            return fetch_bytes(url, timeout=30)
        b64 = data.get("image") if isinstance(data.get("image"), str) else None
        if b64 and not b64.startswith("http"):
            raw = b64.split(",", 1)[-1]
            return base64.b64decode(raw)
        raise HttpError("birefnet returned no image")


class FalMesh3DProvider:
    def generate(self, role: RoleConfig, request: Mesh3DRequest) -> Mesh3DResult:
        if role.provider == "tencent_tokenhub":
            return _tencent_tokenhub_generate(role, request)
        uri = _png_data_uri(request.image_png)
        secret = role.secret or "FAL_KEY"
        if "hunyuan" in (role.model or "") or role.name == "ortho_mesh_fb":
            body = {
                "input_image_url": uri,
                "seed": int(request.seed),
                "textured_mesh": True,
            }
        else:
            body = {"image_url": uri, "seed": int(request.seed)}
        if "style_reference" in json.dumps(body):
            raise HttpError("refusing style_reference in mesh call")
        data = fal_run(role.model, body, secret=secret, timeout=role.timeout_s)
        url = _first_url(data)
        if not url:
            raise HttpError(f"{role.model} returned no mesh url")
        glb = fetch_bytes(url, timeout=60)
        return Mesh3DResult(glb=glb, view_pngs={}, model_id=role.model)


def _tokenhub_glb_url(data: dict[str, Any]) -> str | None:
    items = data.get("data")
    if isinstance(items, dict):
        url = items.get("url")
        return url if isinstance(url, str) and url.startswith("http") else None
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and str(item.get("type") or "").lower() == "glb":
                url = item.get("url")
                if isinstance(url, str) and url.startswith("http"):
                    return url
        for item in items:
            if isinstance(item, dict):
                url = item.get("url")
                if isinstance(url, str) and ".glb" in url.lower():
                    return url
    return _first_url(data)


def _tencent_tokenhub_generate(role: RoleConfig, request: Mesh3DRequest) -> Mesh3DResult:
    secret_name = role.secret or "TENCENT_TOKENHUB_API_KEY"
    headers = {"Authorization": f"Bearer {os.environ.get(secret_name) or ''}"}
    base = tencent_tokenhub_base()
    body: dict[str, Any] = {
        "model": role.model,
        "image_base64": base64.b64encode(request.image_png).decode("ascii"),
        "generate_type": "Normal",
        "enable_pbr": False,
    }
    if "style_reference" in json.dumps(body):
        raise HttpError("refusing style_reference in mesh call")
    _s, submitted = json_request(
        "POST",
        f"{base}/v1/api/3d/submit",
        headers=headers,
        body=body,
        timeout=min(role.timeout_s, 60),
    )
    task_id = submitted.get("id")
    if not task_id:
        raise HttpError(f"tokenhub {role.model} submit returned no id")

    deadline = time.time() + float(role.timeout_s)
    current = submitted
    while time.time() < deadline:
        status = str(current.get("status") or "").lower()
        if status == "completed":
            url = _tokenhub_glb_url(current)
            if not url:
                raise HttpError(f"tokenhub {role.model} completed without glb url")
            glb = fetch_bytes(url, timeout=60)
            return Mesh3DResult(glb=glb, view_pngs={}, model_id=role.model)
        if status in {"failed", "error", "cancelled"}:
            err = current.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise HttpError(f"tokenhub {role.model} failed: {msg or status}")
        time.sleep(2.0)
        _qs, current = json_request(
            "POST",
            f"{base}/v1/api/3d/query",
            headers=headers,
            body={"model": role.model, "id": str(task_id)},
            timeout=30,
        )
    raise HttpError(f"tokenhub {role.model} timed out after {role.timeout_s}s")
