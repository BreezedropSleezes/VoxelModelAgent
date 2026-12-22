"""Local runtime config persistence (outside git) and lightweight connectivity checks."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from svox.runtime.config import load_runtime_config
from svox.runtime.http import (
    dashscope_compat_base,
    local_painter_base,
    openai_base,
    tencent_tokenhub_base,
)

CONFIG_FILENAME = ".runtime-config.json"

ALLOWED_SECRETS = (
    "DASHSCOPE_API_KEY",
    "TENCENT_TOKENHUB_API_KEY",
    "OPENAI_API_KEY",
    "RECRAFT_API_TOKEN",
    "FAL_KEY",
    "BRAVE_API_KEY",
)

ALLOWED_HOSTS = (
    "DASHSCOPE_API_HOST",
    "DASHSCOPE_BASE_URL",
    "TENCENT_TOKENHUB_BASE_URL",
    "OPENAI_BASE_URL",
    "LOCAL_PAINTER_URL",
)

PROFILE_META: dict[str, dict[str, Any]] = {
    "cn": {
        "label": "国内 API（阿里云百炼 + 腾讯云混元 3D）",
        "required": ["DASHSCOPE_API_KEY", "TENCENT_TOKENHUB_API_KEY"],
        "optional": ["BRAVE_API_KEY"],
        "hosts": ["DASHSCOPE_API_HOST", "TENCENT_TOKENHUB_BASE_URL"],
    },
    "cn_local_painter": {
        "label": "国内 API + 本地 LoRA 画师（4080 局域网）",
        "required": ["DASHSCOPE_API_KEY", "TENCENT_TOKENHUB_API_KEY"],
        "optional": ["BRAVE_API_KEY"],
        "hosts": ["LOCAL_PAINTER_URL", "DASHSCOPE_API_HOST", "TENCENT_TOKENHUB_BASE_URL"],
        "local_painter": True,
    },
    "default": {
        "label": "海外 API（OpenAI + Recraft + fal）",
        "required": ["OPENAI_API_KEY", "RECRAFT_API_TOKEN", "FAL_KEY"],
        "optional": ["BRAVE_API_KEY"],
        "hosts": ["OPENAI_BASE_URL"],
    },
}


def settings_path(jobs_root: Path) -> Path:
    return Path(jobs_root) / CONFIG_FILENAME


def mask_secret(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return "*" * len(raw)
    return f"{raw[:4]}...{raw[-4:]}"


def load_saved_settings(jobs_root: Path) -> dict[str, Any]:
    path = settings_path(jobs_root)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def apply_saved_settings_to_env(jobs_root: Path, *, overwrite: bool = False) -> dict[str, Any]:
    saved = load_saved_settings(jobs_root)
    if not saved:
        return {}
    mode = saved.get("mode")
    if mode in {"mock", "prod"} and (overwrite or not os.environ.get("HEARTHVOX_MODELS")):
        os.environ["HEARTHVOX_MODELS"] = mode
    profile = saved.get("profile")
    if profile in PROFILE_META and (overwrite or not os.environ.get("HEARTHVOX_MODELS_PROFILE")):
        if profile == "default":
            os.environ.pop("HEARTHVOX_MODELS_PROFILE", None)
        else:
            os.environ["HEARTHVOX_MODELS_PROFILE"] = profile
    for key, val in (saved.get("secrets") or {}).items():
        if key in ALLOWED_SECRETS and isinstance(val, str) and val.strip():
            if overwrite or not os.environ.get(key):
                os.environ[key] = val.strip()
    for key, val in (saved.get("hosts") or {}).items():
        if key in ALLOWED_HOSTS and isinstance(val, str) and val.strip():
            if overwrite or not os.environ.get(key):
                os.environ[key] = val.strip()
    return saved


def save_settings(jobs_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    existing = load_saved_settings(jobs_root)
    mode = str(payload.get("mode") or existing.get("mode") or os.environ.get("HEARTHVOX_MODELS") or "mock").lower()
    if mode not in {"mock", "prod"}:
        raise ValueError("mode 只能是 mock 或 prod")
    profile = str(
        payload.get("profile")
        or existing.get("profile")
        or os.environ.get("HEARTHVOX_MODELS_PROFILE")
        or "cn"
    ).lower()
    if profile not in PROFILE_META:
        raise ValueError(f"profile 只能是 {', '.join(sorted(PROFILE_META))}")

    secrets = dict(existing.get("secrets") or {})
    for key in payload.get("clear") or []:
        if key in ALLOWED_SECRETS:
            secrets.pop(key, None)
            os.environ.pop(key, None)
    for key, val in (payload.get("secrets") or {}).items():
        if key in ALLOWED_SECRETS and isinstance(val, str) and val.strip():
            secrets[key] = val.strip()

    hosts = dict(existing.get("hosts") or {})
    for key, val in (payload.get("hosts") or {}).items():
        if key in ALLOWED_HOSTS and isinstance(val, str):
            cleaned = val.strip()
            if cleaned:
                hosts[key] = cleaned
            else:
                hosts.pop(key, None)
                os.environ.pop(key, None)

    record = {
        "mode": mode,
        "profile": profile,
        "secrets": secrets,
        "hosts": hosts,
    }
    path = settings_path(jobs_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    os.environ["HEARTHVOX_MODELS"] = mode
    if profile == "default":
        os.environ.pop("HEARTHVOX_MODELS_PROFILE", None)
    else:
        os.environ["HEARTHVOX_MODELS_PROFILE"] = profile
    for key, val in secrets.items():
        os.environ[key] = val
    for key, val in hosts.items():
        os.environ[key] = val
    return record


def current_profile() -> str:
    raw = (os.environ.get("HEARTHVOX_MODELS_PROFILE") or "").strip().lower()
    return raw if raw in PROFILE_META else "default"


def public_config(jobs_root: Path) -> dict[str, Any]:
    cfg = load_runtime_config()
    profile = current_profile()
    meta = PROFILE_META[profile]
    saved = load_saved_settings(jobs_root)

    keys_info: dict[str, dict[str, Any]] = {}
    for key in ALLOWED_SECRETS:
        val = (os.environ.get(key) or "").strip()
        keys_info[key] = {
            "configured": bool(val),
            "masked": mask_secret(val),
        }

    hosts_info = {key: (os.environ.get(key) or "").strip() for key in ALLOWED_HOSTS}
    missing = [key for key in meta["required"] if not keys_info[key]["configured"]]
    any_key = any(info["configured"] for info in keys_info.values())
    needs_setup = (cfg.mode == "prod" and bool(missing)) or (cfg.mode == "mock" and not any_key and not saved)

    return {
        "ok": True,
        "mode": cfg.mode,
        "profile": profile,
        "config_file": cfg.path.name,
        "profiles": PROFILE_META,
        "keys": keys_info,
        "hosts": hosts_info,
        "missing": missing,
        "ready": cfg.mode == "mock" or not missing,
        "needs_setup": needs_setup,
        "saved": bool(saved),
    }


def _http_probe(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> tuple[int | None, str]:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = dict(headers)
    if payload is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=payload, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read(400).decode("utf-8", "replace")
            return int(getattr(res, "status", 200) or 200), raw
    except urllib.error.HTTPError as exc:
        raw = (exc.read(400) or b"").decode("utf-8", "replace")
        return int(exc.code), raw
    except urllib.error.URLError as exc:
        return None, str(exc.reason)
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)


def _probe_key(key: str) -> dict[str, Any]:
    val = (os.environ.get(key) or "").strip()
    if not val:
        return {
            "key": key,
            "ok": False,
            "status": "missing",
            "latency_ms": 0,
            "detail": f"未配置 {key}",
        }
    started = time.time()
    if key == "DASHSCOPE_API_KEY":
        code, raw = _http_probe(
            "GET",
            f"{dashscope_compat_base()}/models",
            headers={"Authorization": f"Bearer {val}"},
        )
        ok = code == 200
        detail = "百炼已连通" if ok else _format_probe_error(code, raw)
    elif key == "TENCENT_TOKENHUB_API_KEY":
        # Lightweight query with a dummy id: 0 credits consumed, still validates network + auth.
        code, raw = _http_probe(
            "POST",
            f"{tencent_tokenhub_base()}/v1/api/3d/query",
            headers={"Authorization": f"Bearer {val}"},
            body={"model": "hy-3d-express", "id": "hearthvox-ping-0"},
        )
        if code is None:
            ok = False
            detail = _format_probe_error(code, raw)
        elif code in {401, 403}:
            ok = False
            detail = f"鉴权失败 (HTTP {code})，请检查 TENCENT_TOKENHUB_API_KEY"
        else:
            ok = True
            detail = f"TokenHub 已连通 (HTTP {code})"
    elif key == "OPENAI_API_KEY":
        code, raw = _http_probe(
            "GET",
            f"{openai_base()}/models",
            headers={"Authorization": f"Bearer {val}"},
        )
        ok = code == 200
        detail = "OpenAI 已连通" if ok else _format_probe_error(code, raw)
    elif key == "RECRAFT_API_TOKEN":
        code, raw = _http_probe(
            "GET",
            "https://external.api.recraft.ai/v1/users/me",
            headers={"Authorization": f"Bearer {val}"},
        )
        ok = code == 200
        detail = "Recraft 已连通" if ok else _format_probe_error(code, raw)
    elif key == "FAL_KEY":
        code, raw = _http_probe(
            "GET",
            "https://queue.fal.run/fal-ai/trellis-2/requests/hearthvox-ping-0/status",
            headers={"Authorization": f"Key {val}"},
        )
        if code is None:
            ok = False
            detail = _format_probe_error(code, raw)
        elif code in {401, 403}:
            ok = False
            detail = f"鉴权失败 (HTTP {code})，请检查 FAL_KEY"
        else:
            ok = True
            detail = f"fal 已连通 (HTTP {code})"
    else:
        ok = True
        detail = "已填写（可选）"
    latency_ms = int((time.time() - started) * 1000)
    return {
        "key": key,
        "ok": ok,
        "status": "ok" if ok else "error",
        "latency_ms": latency_ms,
        "detail": detail,
    }


def _format_probe_error(code: int | None, raw: str) -> str:
    snippet = (raw or "").strip().replace("\n", " ")[:140]
    if code is None:
        return f"网络不通：{snippet or '连接失败'}"
    if code in {401, 403}:
        return f"鉴权失败 (HTTP {code})，请检查 API Key"
    return f"HTTP {code}: {snippet or '请求失败'}"


def _probe_local_painter() -> dict[str, Any]:
    url = f"{local_painter_base()}/health"
    started = time.time()
    code, raw = _http_probe("GET", url, headers={}, timeout=6.0)
    ok = code == 200
    detail = f"本地画师已连通 ({local_painter_base()})" if ok else _format_probe_error(code, raw)
    return {
        "key": "LOCAL_PAINTER_URL",
        "ok": ok,
        "status": "ok" if ok else "error",
        "latency_ms": int((time.time() - started) * 1000),
        "detail": detail,
    }


def check_connectivity(jobs_root: Path) -> dict[str, Any]:
    info = public_config(jobs_root)
    if info["mode"] == "mock":
        return {
            "ok": True,
            "mode": "mock",
            "profile": info["profile"],
            "checks": [],
            "message": "当前是 mock 演示模式（不连外网）。切到「正式 API」并填好钥匙后再检测连通性。",
        }
    meta = PROFILE_META[info["profile"]]
    checks = [_probe_key(key) for key in meta["required"]]
    if meta.get("local_painter"):
        checks.append(_probe_local_painter())
    all_ok = all(item["ok"] for item in checks)
    return {
        "ok": all_ok,
        "mode": "prod",
        "profile": info["profile"],
        "checks": checks,
        "message": "全部必填 API 已连通，可以直接开跑。" if all_ok else "部分 API 未配置或未连通，请看明细。",
    }
