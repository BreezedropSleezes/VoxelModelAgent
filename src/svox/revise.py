"""One-shot revision classifier. Not a loop. Never paints."""

from __future__ import annotations

import json
import re
from typing import Any

from svox.fsm import missing_secrets
from svox.runtime import ChatRequest, Runtime

TARGETS = frozenset({"s4_op", "s3_retry", "s2_retry", "reject"})

SYSTEM = (
    "Classify a voxel-model revision. Reply JSON only: "
    '{"target":"s4_op"|"s3_retry"|"s2_retry"|"reject","op":string|null,"reason":string}. '
    "s4_op: color, palette, peppering, cavity, local thickness, longer leaves on the same silhouette. "
    "s3_retry: proportion, missing part, extra corner, silhouette, side/top wrong. "
    "s2_retry: wrong object identity. "
    "reject: building, tavern, house, official voxel asset. "
    "Do not paint. Do not emit voxels or MagicaVoxel bytes."
)

_JSON_OBJ = re.compile(r"\{[^{}]*\}", re.S)


def classify_by_keywords(text: str) -> dict[str, Any]:
    blob = (text or "").strip()
    low = blob.lower()
    if any(k in blob or k in low for k in ("酒馆", "房子", "房屋", "建筑", "cottage", "tavern", "house", "building")):
        if "形状" not in blob and "shaped" not in low:
            return {"target": "reject", "op": None, "reason": "building"}
    if any(k in blob for k in ("根本不是", "不是这个", "换一个", "错了对象")) or "wrong object" in low:
        return {"target": "s2_retry", "op": None, "reason": "wrong object"}
    if any(
        k in blob
        for k in ("缺了一", "侧面", "顶视", "三视", "比例", "多出来", "剪影", "厚度不对", "缺了部件")
    ):
        return {"target": "s3_retry", "op": None, "reason": "views"}
    return {"target": "s4_op", "op": "restylize", "reason": "local stylize"}


def parse_classification(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    blob = text.strip()
    if "```" in blob:
        chunk = blob.split("```", 2)[1]
        blob = chunk[4:] if chunk.lstrip().startswith("json") else chunk
    data = None
    try:
        data = json.loads(blob)
    except json.JSONDecodeError:
        match = _JSON_OBJ.search(text)
        if match:
            try:
                data = json.loads(match.group(0))
            except json.JSONDecodeError:
                data = None
    if not isinstance(data, dict):
        return None
    target = data.get("target")
    if target not in TARGETS:
        return None
    return {
        "target": target,
        "op": data.get("op"),
        "reason": str(data.get("reason") or ""),
    }


def classify_revision(text: str, runtime: Runtime) -> dict[str, Any]:
    """Structured {target, op, reason}. Prod uses planner once; mock uses keywords. Never paint."""
    if runtime.config.mode != "prod":
        return classify_by_keywords(text)
    miss = missing_secrets(runtime, "revise")
    if miss:
        return {
            "target": "blocked",
            "op": None,
            "reason": "missing keys",
            "missing": miss,
        }
    resp = runtime.chat(
        "planner",
        ChatRequest(
            messages=[
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": text},
            ]
        ),
    )
    parsed = parse_classification(resp.text)
    if parsed:
        return parsed
    return classify_by_keywords(text)
