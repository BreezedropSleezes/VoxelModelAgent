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


class OpenAIChatProvider:
    def complete(self, role: RoleConfig, request: ChatRequest) -> ChatResponse:
        extra = role.extra or {}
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


class ProdImageProvider:
    def generate(self, role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
        if role.provider == "recraft":
            return _recraft_generate(role, request)
        if role.provider == "openai":
            return _openai_image_generate(role, request)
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
