"""S2 ReAct loop. Mock uses a scripted policy; prod asks the planner."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from svox.concept.gate import explain_codes
from svox.concept.style_refs import retrieve_style_hints
from svox.concept.tools import ConceptTools, ToolError
from svox.runtime import ChatRequest, Runtime, ToolCall

MAX_STEPS = 16

S2_TOOLS = [
    {
        "name": "web_search",
        "description": "Search the public web for appearance and colors. Not a reference image.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}, "k": {"type": "integer"}},
        },
    },
    {
        "name": "fetch_image",
        "description": "Fetch a URL returned by this turn's web_search. Bytes are ephemeral.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "vision_describe",
        "description": "Describe an ephemeral, artifact, or candidate image as JSON. No pixels returned.",
        "parameters": {"type": "object", "properties": {"source": {"type": "object"}}},
    },
    {
        "name": "palette_extract",
        "description": "Extract a small RGB palette from a source image.",
        "parameters": {"type": "object", "properties": {"source": {"type": "object"}, "k": {"type": "integer"}}},
    },
    {
        "name": "style_brief",
        "description": "Fill the painter brief. Provide the object's own concise English subject, 2-4 simple chunky masses, and 3-6 natural #RRGGBB colors.",
        "parameters": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "Concise English object name, e.g. 'ribbed orange pumpkin with green stem'"},
                "text": {"type": "string"},
                "masses": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "2-4 simple chunky volume descriptions for this specific object",
                },
                "colors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "3-6 natural #RRGGBB hex colors for this specific object",
                },
                "assumption": {"type": "string"},
                "category": {"type": "string"},
            },
        },
    },
    {
        "name": "generate_concept",
        "description": "Paint 1-4 t2i concept images. Do not pass ephemeral ids.",
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {"type": "string"},
                "n": {"type": "integer"},
                "seeds": {"type": "array", "items": {"type": "integer"}},
            },
        },
    },
    {
        "name": "ask_user",
        "description": "Pause for a closed question.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
                "why": {"type": "string"},
            },
        },
    },
    {
        "name": "reject_building",
        "description": "End the turn: buildings, official assets, or characters.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "reason": {"type": "string"},
                "evidence": {"type": "string"},
            },
            "required": ["code"],
        },
    },
]

SYSTEM = (
    "You are the S2 planner for HearthVox. Tools only. No pixels, no URLs in painter prompts. "
    "Independent props/items/plants/animals only. Reject buildings and official voxel assets. "
    "If ortho three-views are already present, do not paint. "
    "Workflow: 1) call style_brief first with the object's own English subject, 2-4 chunky masses, and 3-6 natural #RRGGBB colors; "
    "2) call generate_concept(mode='t2i', n=4) to paint candidates; "
    "3) if all candidates fail hard_pass and paint_rounds < 2, adjust and call generate_concept once more. "
    "Use the provided style_hints as aesthetic guidance for chunky volume granularity and muted earthy/stylized #RRGGBB colors, "
    "while keeping the object's own natural colors and shape. "
    "Never stop with plain text before calling generate_concept. "
    "Budget: 16 steps, 2 paint rounds of 4, 2 questions."
)


def _ortho_ready(bundle: dict[str, Any]) -> bool:
    if bundle.get("route") != "p1_ortho" or bundle.get("status") != "ready":
        return False
    slots = {
        (a.get("source") or {}).get("slot")
        for a in bundle.get("artifacts") or []
        if (a.get("image") or {}).get("eligible_for_p1")
    }
    return {"front", "side", "top"} <= slots


def _is_building(prompt: str) -> bool:
    blob = (prompt or "").lower()
    keys = (
        "酒馆",
        "房屋",
        "房子",
        "建筑",
        "城墙",
        "屋顶",
        "谷仓",
        "cottage",
        "tavern",
        "house",
        "building",
        "barn",
        "castle",
    )
    if any(k in prompt or k in blob for k in keys) and "形状" not in prompt and "shaped" not in blob:
        return True
    return False


def scripted_step(tools: ConceptTools, bundle: dict[str, Any]) -> list[ToolCall] | str:
    """Return tool calls, or a terminal token: skip / wait_pick / reject."""
    reject_code = (bundle.get("rejection") or {}).get("code") or ""
    if (
        bundle.get("route") == "rejected"
        or reject_code in {"BUILDING", "COPYRIGHT_ASSET"}
        or _is_building(tools.prompt)
    ):
        return [
            ToolCall(
                "reject_building",
                {
                    "code": "OFFICIAL_ASSET_REJECTED" if reject_code == "COPYRIGHT_ASSET" else "BUILDING_REJECTED",
                    "reason": "architectural" if reject_code != "COPYRIGHT_ASSET" else "official_asset",
                    "evidence": tools.prompt[:80],
                },
            )
        ]
    if bundle.get("status") == "needs_user":
        return [
            ToolCall(
                "ask_user",
                {
                    "question": str(((bundle.get("questions") or [{}])[0]).get("text") or "过门 A"),
                    "options": ["只做这件独立物体", "取消"],
                    "why": "gate_a",
                },
            )
        ]
    if _ortho_ready(bundle):
        return "skip"
    if tools.brief is None:
        return [ToolCall("style_brief", {"text": tools.prompt, "category": tools.category})]
    if tools.search_calls == 0:
        return [ToolCall("web_search", {"query": f"{tools.prompt} standalone object white background", "k": 6})]
    if tools.paint_rounds == 0:
        return [ToolCall("generate_concept", {"mode": "t2i", "n": 4})]
    passing = [c for c in tools.candidates if c.get("hard_pass")]
    if passing:
        return "wait_pick"
    if tools.paint_rounds < 2:
        return [ToolCall("generate_concept", {"mode": "t2i", "n": 4})]
    return "failed"


def run_s2(
    *,
    runtime: Runtime,
    jobs_root: str | Path,
    job_id: str,
    bundle: dict[str, Any],
) -> dict[str, Any]:
    jobs_root = Path(jobs_root)
    (jobs_root / job_id).mkdir(parents=True, exist_ok=True)
    tools = ConceptTools(runtime=runtime, jobs_root=jobs_root, job_id=job_id, bundle=bundle)
    style_hints = retrieve_style_hints(tools.prompt, tools.category)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        {
            "role": "user",
            "content": json.dumps(
                {
                    "prompt": tools.prompt,
                    "route": bundle.get("route"),
                    "category": tools.category,
                    "style_hints": style_hints,
                },
                ensure_ascii=False,
            ),
        },
    ]
    observations: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    terminal = None
    ask_payload = None
    reject_payload = None
    last_error: str | None = None
    last_assistant_text: str | None = None
    nudges = 0

    for step in range(MAX_STEPS):
        if runtime.config.mode == "mock":
            nxt = scripted_step(tools, bundle)
        else:
            resp = runtime.chat(
                "planner",
                ChatRequest(messages=messages, tools=S2_TOOLS),
            )
            if resp.text:
                last_assistant_text = resp.text.strip()[:300]
            if resp.tool_calls:
                nxt = resp.tool_calls
            elif any(c.get("hard_pass") for c in tools.candidates):
                nxt = "wait_pick"
            elif tools.paint_rounds == 0 and nudges < 1:
                nudges += 1
                messages.append({"role": "assistant", "content": resp.text or ""})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "不要只回复文字。请直接调用工具推进："
                            + ("请调用 generate_concept(mode='t2i', n=4) 生成概念图。" if tools.brief else "先调用 style_brief，再调用 generate_concept(mode='t2i', n=4) 生成概念图。")
                        ),
                    }
                )
                trace.append({"step": step + 1, "tool": None, "ok": False, "note": "模型未调用工具，已提醒继续"})
                continue
            else:
                nxt = "failed"
        if nxt == "skip":
            terminal = "skip"
            break
        if nxt == "wait_pick":
            terminal = "wait_pick"
            break
        if nxt == "failed":
            terminal = "failed"
            break
        if isinstance(nxt, list):
            for call in nxt:
                raw_args = call.arguments
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        raw_args = {}
                try:
                    result = tools.dispatch(call.name, raw_args if isinstance(raw_args, dict) else {})
                    step_ok = not (isinstance(result, dict) and result.get("ok") is False)
                    step_err = str(result.get("error") or "") if isinstance(result, dict) else ""
                except ToolError as exc:
                    result = {"ok": False, "error": str(exc)}
                    step_ok = False
                    step_err = str(exc)
                if step_err:
                    last_error = f"{call.name}: {step_err}"
                trace.append(
                    {
                        "step": step + 1,
                        "tool": call.name,
                        "ok": step_ok,
                        **({"error": step_err[:240]} if step_err else {}),
                        **(
                            {"candidates": len(result.get("candidates") or [])}
                            if call.name == "generate_concept" and isinstance(result, dict) and "candidates" in result
                            else {}
                        ),
                    }
                )
                observations.append({"tool": call.name, "result": _strip_pixels(result)})
                messages.append({"role": "assistant", "content": json.dumps({"name": call.name, "arguments": raw_args}, ensure_ascii=False)})
                messages.append({"role": "user", "content": json.dumps(_strip_pixels(result), ensure_ascii=False)[:4000]})
                if call.name == "ask_user" and isinstance(result, dict) and result.get("status") == "ask":
                    ask_payload = result
                    terminal = "ask"
                    break
                if call.name == "reject_building":
                    reject_payload = result
                    terminal = "rejected"
                    break
            if terminal in {"ask", "rejected"}:
                break
            passing = [c for c in tools.candidates if c.get("hard_pass")]
            if runtime.config.mode == "mock" and passing and tools.paint_rounds:
                terminal = "wait_pick"
                break

    tools.purge_research()
    status = terminal or "failed"
    sheet = None
    if status == "skip":
        sheet = write_skip_sheet(tools)
    detail = _s2_detail(status, tools, trace, last_error, last_assistant_text)
    payload = {
        "ok": status not in {"rejected", "failed"},
        "id": job_id,
        "status": status,
        "route": bundle.get("route"),
        "candidates": [_public_candidate(c, job_id) for c in tools.candidates],
        "question": (ask_payload or {}).get("question"),
        "options": (ask_payload or {}).get("options"),
        "rejection": reject_payload,
        "concept_sheet": sheet,
        "recommended_res": (tools.brief or {}).get("recommended_res") or style_hints.get("recommended_res"),
        "paints": tools.paint_rounds,
        "message": _s2_message(status, tools, detail),
        "detail": detail,
        "trace": trace,
    }
    state_path = jobs_root / job_id / "s2_state.json"
    state_path.write_text(json.dumps({**payload, "bundle_id": tools.bundle_id}, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _s2_detail(
    status: str,
    tools: ConceptTools,
    trace: list[dict[str, Any]],
    last_error: str | None,
    last_assistant_text: str | None,
) -> str | None:
    if status != "failed":
        return None
    if tools.candidates:
        reasons: list[str] = []
        for idx, cand in enumerate(tools.candidates[:4], start=1):
            rs = cand.get("reasons") or explain_codes(cand.get("codes"), cand.get("metrics"))
            reasons.append(f"图{idx}: {'；'.join(rs) if rs else '未通过门控'}")
        return f"已生成 {len(tools.candidates)} 张概念图，但全部未通过硬指标门控（{' | '.join(reasons)}）。"
    if last_error:
        return f"未能生成概念图：{last_error}"
    called = [t["tool"] for t in trace if t.get("tool")]
    called_txt = " -> ".join(called) if called else "无"
    if last_assistant_text:
        return f"未能生成概念图：规划模型未调用生图工具（已执行：{called_txt}；模型回复：{last_assistant_text}）。"
    return f"未能生成概念图：规划模型未调用生图工具（已执行：{called_txt}）。"


def _s2_message(status: str, tools: ConceptTools, detail: str | None = None) -> str:
    if status == "skip":
        return "已有合格正交三视，概念图跳过。过门 C 确认后可开炉。"
    if status == "wait_pick":
        n = sum(1 for c in tools.candidates if c.get("hard_pass"))
        return f"出了 {len(tools.candidates)} 张概念图，其中 {n} 张过硬指标。点选一张锁定外观。还不能开炉。"
    if status == "rejected":
        return "拒收：不做建筑或官方体素复刻。概念图一张都没有。"
    if status == "ask":
        return "过门 A/B 需要你选一下。"
    if status == "failed":
        if detail:
            return f"概念图这一轮没过门，停在 S2。{detail}"
        return "概念图这一轮没过门，停在 S2。"
    return "概念图循环结束。"


def _public_candidate(cand: dict[str, Any], job_id: str) -> dict[str, Any]:
    del job_id
    rel = str(cand.get("path") or "").replace("\\", "/")
    codes = cand.get("codes") or []
    metrics = cand.get("metrics") or {}
    reasons = cand.get("reasons") or explain_codes(codes, metrics)
    return {
        "id": cand["id"],
        "url": f"/jobs/{rel}",
        "hard_pass": cand["hard_pass"],
        "codes": codes,
        "reasons": reasons,
        "metrics": metrics,
        "seed": cand.get("seed"),
        "score": cand.get("score"),
        "assumption": cand.get("assumption"),
        "selectable": bool(cand.get("hard_pass")),
    }


def _strip_pixels(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: v
            for k, v in obj.items()
            if k not in {"png", "image", "pixels", "data_url", "b64"}
        }
    return obj


def write_skip_sheet(tools: ConceptTools) -> dict[str, Any]:
    sheet = {
        "schema": "concept_sheet/1",
        "bundle_id": tools.bundle_id,
        "pick_id": None,
        "image_path": None,
        "sidecar_path": None,
        "layout": "single",
        "palette_hint": [],
        "viewpoint": None,
        "category": tools.category,
        "subject": tools.prompt,
        "assumption": None,
        "gate": {"mode": "skip", "hard_pass": True, "metrics": {}, "codes": []},
        "candidates": [],
        "refs": [],
        "skip": {
            "reason": "ortho_views_present",
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    path = tools.jobs_root / tools.job_id / "concept_sheet.json"
    path.write_text(json.dumps(sheet, ensure_ascii=False, indent=2), encoding="utf-8")
    return sheet


def pick_concept(*, jobs_root: str | Path, job_id: str, pick_id: str) -> dict[str, Any]:
    jobs_root = Path(jobs_root)
    state_path = jobs_root / job_id / "s2_state.json"
    if not state_path.is_file():
        raise ValueError("还没有概念图循环")
    state = json.loads(state_path.read_text(encoding="utf-8"))
    chosen = None
    for cand in state.get("candidates") or []:
        if cand.get("id") == pick_id:
            chosen = cand
            break
    if not chosen:
        raise ValueError("没有这张候选")
    if not chosen.get("hard_pass") or not chosen.get("selectable"):
        raise ValueError("硬失败不可点选")
    sidecar_rel = None
    image_rel = None
    for cand in state["candidates"]:
        if cand["id"] == pick_id:
            # url is /jobs/<rel>
            url = cand.get("url") or ""
            image_rel = url[len("/jobs/") :] if url.startswith("/jobs/") else url
            sidecar_rel = image_rel[:-4] + ".json" if image_rel.endswith(".png") else None
    sidecar = {}
    if sidecar_rel:
        side_path = jobs_root / sidecar_rel
        if side_path.is_file():
            sidecar = json.loads(side_path.read_text(encoding="utf-8"))
    refs = [dict(r, retained=False) for r in (sidecar.get("refs") or [])]
    for r in refs:
        if r.get("retained") is not False:
            raise ValueError("refs must be retained=false")
        if "data:" in json.dumps(r) or r.get("path"):
            raise ValueError("refs must not keep image bytes")
    sheet = {
        "schema": "concept_sheet/1",
        "bundle_id": sidecar.get("bundle_id") or state.get("bundle_id"),
        "pick_id": pick_id,
        "image_path": image_rel,
        "sidecar_path": sidecar_rel,
        "layout": "single",
        "palette_hint": [c.get("rgb") for c in (sidecar.get("palette") or []) if c.get("rgb")],
        "viewpoint": (sidecar.get("reasoning") or {}).get("viewpoint"),
        "category": (sidecar.get("reasoning") or {}).get("category"),
        "recommended_res": (sidecar.get("reasoning") or {}).get("recommended_res"),
        "subject": (sidecar.get("reasoning") or {}).get("subject"),
        "assumption": (sidecar.get("reasoning") or {}).get("assumption"),
        "gate": {
            "mode": "interactive",
            "hard_pass": True,
            "metrics": chosen.get("metrics") or {},
            "codes": chosen.get("codes") or [],
        },
        "candidates": [
            {"id": c["id"], "hard_pass": c.get("hard_pass"), "seed": c.get("seed")}
            for c in state.get("candidates") or []
        ],
        "refs": refs,
        "skip": None,
    }
    out = jobs_root / job_id / "concept_sheet.json"
    out.write_text(json.dumps(sheet, ensure_ascii=False, indent=2), encoding="utf-8")
    gates_path = jobs_root / job_id / "gates.json"
    gates = {}
    if gates_path.is_file():
        gates = json.loads(gates_path.read_text(encoding="utf-8"))
    gates["B"] = True
    gates["B_pick"] = pick_id
    gates_path.write_text(json.dumps(gates, ensure_ascii=False, indent=2), encoding="utf-8")
    state["status"] = "picked"
    state["pick_id"] = pick_id
    state["concept_sheet"] = sheet
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "id": job_id,
        "pick_id": pick_id,
        "concept_sheet": sheet,
        "recommended_res": sheet.get("recommended_res"),
        "image": f"/jobs/{image_rel}" if image_rel else None,
        "can_forge": False,
        "message": "外观锁了（过门 B）。下一刀才出正交三视，还不能开炉。",
    }
