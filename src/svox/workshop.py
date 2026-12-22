"""Workshop turn helpers: ingest chat, FSM A–D, Gate C, then maybe S4.

HTTP stays in serve.py. This module never invents a procedural theme.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from svox.concept.loop import pick_concept, run_s2
from svox.fsm import apply_fsm, load_fsm, missing_secrets, save_fsm
from svox.ingest import IngestFile, ingest
from svox.normalize import normalize_job
from svox.ortho.pipeline import load_viewset, run_s3, viewset_ready
from svox.pipeline import execute
from svox.revise import classify_revision
from svox.runtime import Runtime, load_runtime

_SAFE_ID = re.compile(r"[^a-zA-Z0-9_-]+")
_BOUNDARY = re.compile(r"boundary=(\"?)([^\";]+)\1", re.I)
_DATA_URL = re.compile(r"^data:([^;,]+)?(;base64)?,", re.I)

ROUTE_NOTES = {
    "research_then_concept": "收件了。路线是先出概念图（下一刀），现在还不能开炉。不会拿胡萝卜文法凑数。",
    "concept_then_p1": "收到参考图。还要先锁外观、再出正交三视，现在不能开炉。",
    "p1_ortho": "三视齐了。过门 C：请确认正/侧/顶就是要烧的那三张，再开炉。",
    "mesh_later": "网格收到了，这一版先存档，不开炉。",
    "rejected": "拒收，不进炉。",
}

REJECTION_NOTES = {
    "BUILDING": "拒收：不做房屋、酒馆、室内这类建筑。",
    "COPYRIGHT_ASSET": "拒收：不收 .qb / .vox 官方体素零件。",
    "VIDEO": "拒收：不收视频或动图。",
    "UNSUPPORTED_TYPE": "拒收：这种文件用不了。",
    "TOO_LARGE": "拒收：文件太大。",
    "DECOMPRESSION_BOMB": "拒收：图解出来太大。",
    "TOO_MANY_FILES": "拒收：一次最多 6 个视觉文件。",
}


def safe_job_id(value: str | None) -> str:
    import time

    if value:
        cleaned = _SAFE_ID.sub("-", value).strip("-")[:48]
        if cleaned:
            return cleaned
    return f"job-{int(time.time() * 1000)}"


def decode_payload(payload: str | bytes) -> bytes:
    if isinstance(payload, bytes):
        if not payload:
            raise ValueError("empty image payload")
        return payload
    raw = (payload or "").strip()
    if not raw:
        raise ValueError("empty image payload")
    match = _DATA_URL.match(raw)
    if match:
        import base64

        return base64.b64decode(raw[match.end() :])
    import base64

    return base64.b64decode(raw)


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[tuple[str, str, str, bytes]]]:
    """Return (fields, files) where files are (field_name, filename, content_type, data)."""
    match = _BOUNDARY.search(content_type or "")
    if not match:
        raise ValueError("multipart boundary missing")
    boundary = match.group(2).encode("ascii", "replace")
    delim = b"--" + boundary
    parts = body.split(delim)
    fields: dict[str, str] = {}
    files: list[tuple[str, str, str, bytes]] = []
    for part in parts:
        if not part or part in {b"--", b"--\r\n", b"--\n"} or part.startswith(b"--"):
            continue
        chunk = part[2:] if part.startswith(b"\r\n") else part
        header_blob, sep, data = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        if data.endswith(b"\r\n"):
            data = data[:-2]
        if data.endswith(b"--"):
            data = data[:-2].rstrip(b"\r\n")
        headers = header_blob.decode("utf-8", "replace")
        dispo = ""
        ctype = "application/octet-stream"
        for line in headers.split("\r\n"):
            lower = line.lower()
            if lower.startswith("content-disposition:"):
                dispo = line.split(":", 1)[1].strip()
            elif lower.startswith("content-type:"):
                ctype = line.split(":", 1)[1].strip()
        name_m = re.search(r'name="([^"]*)"', dispo)
        fn_m = re.search(r'filename="([^"]*)"', dispo)
        name = name_m.group(1) if name_m else ""
        if fn_m is not None:
            files.append((name, fn_m.group(1) or "upload.bin", ctype, data))
        else:
            fields[name] = data.decode("utf-8", "replace")
    return fields, files


def _files_from_json(payload: dict[str, Any]) -> list[IngestFile]:
    out: list[IngestFile] = []
    for slot in ("front", "side", "top"):
        raw = payload.get(slot)
        if not raw:
            continue
        out.append(IngestFile(data=decode_payload(raw), filename=f"{slot}.png", slot=slot))
    for item in payload.get("files") or []:
        if not isinstance(item, dict):
            continue
        raw = item.get("data") or item.get("content") or ""
        if not raw:
            continue
        slot = item.get("slot") if item.get("slot") in {"front", "side", "top"} else None
        out.append(
            IngestFile(
                data=decode_payload(raw),
                filename=str(item.get("filename") or "upload.bin"),
                content_type=str(item.get("content_type") or ""),
                slot=slot,
            )
        )
    return out


def _files_from_multipart(
    fields: dict[str, str], files: list[tuple[str, str, str, bytes]]
) -> tuple[str, str, int | None, list[IngestFile]]:
    prompt = fields.get("prompt") or fields.get("text") or ""
    negative = fields.get("negative") or ""
    seed_raw = fields.get("seed")
    seed = int(seed_raw) if seed_raw not in (None, "") else None
    out: list[IngestFile] = []
    for name, filename, ctype, data in files:
        slot = name if name in {"front", "side", "top"} else None
        if name in {"attach", "file", "files", "extra"}:
            slot = None
        out.append(IngestFile(data=data, filename=filename, content_type=ctype, slot=slot))
    return prompt, negative, seed, out


def _can_confirm_c(bundle: dict[str, Any]) -> bool:
    if bundle.get("route") != "p1_ortho" or bundle.get("status") != "ready":
        return False
    slots = {
        art.get("source", {}).get("slot")
        for art in bundle.get("artifacts") or []
        if art.get("image", {}) and art.get("image", {}).get("eligible_for_p1")
    }
    return {"front", "side", "top"} <= slots


def _message_for(bundle: dict[str, Any]) -> str:
    rejection = bundle.get("rejection") or {}
    if bundle.get("route") == "rejected":
        code = rejection.get("code") or ""
        return REJECTION_NOTES.get(code) or rejection.get("message") or ROUTE_NOTES["rejected"]
    questions = bundle.get("questions") or []
    if bundle.get("status") == "needs_user" and questions:
        return "过门 A：" + str(questions[0].get("text") or "")
    return ROUTE_NOTES.get(bundle.get("route") or "", "收件了。")


def bundle_response(bundle_dict: dict[str, Any], *, gate_c: bool = False) -> dict[str, Any]:
    can_c = _can_confirm_c(bundle_dict)
    rejected = bundle_dict.get("route") == "rejected"
    return {
        "ok": not rejected,
        "id": bundle_dict.get("job_id"),
        "bundle": bundle_dict,
        "route": bundle_dict.get("route"),
        "status": bundle_dict.get("status"),
        "gate_a": (bundle_dict.get("questions") or [{}])[0].get("text")
        if bundle_dict.get("questions")
        else None,
        "can_confirm_c": can_c,
        "can_forge": bool(gate_c and can_c),
        "message": _message_for(bundle_dict),
        "error": None
        if not rejected
        else ((bundle_dict.get("rejection") or {}).get("message") or _message_for(bundle_dict)),
    }


def load_bundle_dict(jobs_root: Path, job_id: str) -> dict[str, Any]:
    path = jobs_root / job_id / "input_bundle.json"
    if not path.is_file():
        raise ValueError("没有这份工单的收件包")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("input_bundle.json 损坏")
    return data


def load_gates(jobs_root: Path, job_id: str) -> dict[str, Any]:
    path = jobs_root / job_id / "gates.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def write_gates(jobs_root: Path, job_id: str, gates: dict[str, Any]) -> None:
    path = jobs_root / job_id / "gates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(gates, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_bundle(jobs_root: Path, job_id: str, bundle: dict[str, Any]) -> None:
    path = jobs_root / job_id / "input_bundle.json"
    path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")


def _drop_volume_exports(jobs_root: Path, job_id: str) -> None:
    for ext in (".glb", ".vox", ".qb", ".job.json"):
        path = jobs_root / job_id / f"{job_id}{ext}"
        if path.is_file():
            path.unlink()


def _clear_gates(jobs_root: Path, job_id: str, *names: str) -> dict[str, Any]:
    gates = load_gates(jobs_root, job_id)
    for name in names:
        gates.pop(name, None)
        gates.pop(f"{name}_at", None)
        gates.pop(f"{name}_pick", None)
        gates.pop(f"{name}_iou", None)
    write_gates(jobs_root, job_id, gates)
    return gates


def _missing_message(keys: list[str], stop_at: str) -> str:
    joined = "、".join(keys)
    if stop_at == "gate_a":
        return f"缺 {joined}，停在过门 A 之后。不能出概念图。"
    if stop_at == "gate_b":
        return f"缺 {joined}，停在过门 B 之后。侧顶厚度未定。不拿程序化主题凑。"
    if stop_at == "gate_d":
        return f"改稿分类需要 {joined}。"
    return f"缺 {joined}，停在过门。"


def handle_ingest(
    *,
    jobs_root: Path,
    payload: dict[str, Any] | None = None,
    multipart_fields: dict[str, str] | None = None,
    multipart_files: list[tuple[str, str, str, bytes]] | None = None,
) -> dict[str, Any]:
    payload = payload or {}
    if multipart_fields is not None:
        prompt, negative, seed, files = _files_from_multipart(multipart_fields, multipart_files or [])
        job_id = safe_job_id(multipart_fields.get("id") or payload.get("id"))
    else:
        prompt = str(payload.get("prompt") or payload.get("text") or "")
        negative = str(payload.get("negative") or "")
        seed = int(payload["seed"]) if payload.get("seed") not in (None, "") else None
        files = _files_from_json(payload)
        job_id = safe_job_id(payload.get("id"))

    bundle = ingest(
        job_id=job_id,
        jobs_root=jobs_root,
        prompt=prompt,
        negative=negative,
        files=files,
        seed=seed,
    )
    data = bundle.to_dict()
    job_id = str(data.get("job_id") or job_id)
    resp = bundle_response(data, gate_c=False)
    if data.get("route") == "rejected":
        state = "rejected"
    elif data.get("status") == "needs_user":
        state = "gate_a"
    elif data.get("route") == "p1_ortho":
        state = "s3"
    else:
        state = "s2"
    return apply_fsm(jobs_root, job_id, resp, state=state, event="ingest")


def handle_s2_run(*, jobs_root: Path, job_id: str, runtime: Runtime | None = None) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    bundle = load_bundle_dict(jobs_root, job_id)
    runtime = runtime or load_runtime()
    needs_models = bundle.get("route") in {"research_then_concept", "concept_then_p1"} and bundle.get(
        "status"
    ) != "needs_user"
    if needs_models:
        miss = missing_secrets(runtime, "s2")
        if miss:
            payload = {
                "ok": False,
                "id": job_id,
                "status": "blocked",
                "can_forge": False,
                "can_confirm_c": False,
                "candidates": [],
                "message": _missing_message(miss, "gate_a"),
                "error": _missing_message(miss, "gate_a"),
            }
            return apply_fsm(
                jobs_root,
                job_id,
                payload,
                event="s2",
                missing=miss,
                stop_at="gate_a",
            )
    result = run_s2(runtime=runtime, jobs_root=jobs_root, job_id=job_id, bundle=bundle)
    result["can_forge"] = False
    result["can_confirm_c"] = bool(result.get("status") == "skip" and _can_confirm_c(bundle))
    status = result.get("status")
    if status == "rejected":
        state = "rejected"
    elif status == "skip":
        state = "s3"
    elif status == "wait_pick":
        state = "gate_b"
    elif status == "ask":
        state = "gate_a"
    else:
        state = "s2"
    return apply_fsm(jobs_root, job_id, result, state=state, event="s2")


def handle_s2_pick(*, jobs_root: Path, job_id: str, pick_id: str) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    result = pick_concept(jobs_root=jobs_root, job_id=job_id, pick_id=str(pick_id or ""))
    result["can_forge"] = False
    result["can_confirm_c"] = False
    return apply_fsm(jobs_root, job_id, result, state="s3", event="pick")


_RUNNING_S3: set[str] = set()


def handle_s3_run(*, jobs_root: Path, job_id: str, runtime: Runtime | None = None) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    bundle = load_bundle_dict(jobs_root, job_id)
    sheet = None
    sheet_path = jobs_root / job_id / "concept_sheet.json"
    if sheet_path.is_file():
        sheet = json.loads(sheet_path.read_text(encoding="utf-8"))
    runtime = runtime or load_runtime()
    _RUNNING_S3.add(job_id)
    try:
        result = run_s3(
            runtime=runtime,
            jobs_root=jobs_root,
            job_id=job_id,
            bundle=bundle,
            concept_sheet=sheet,
        )
    finally:
        _RUNNING_S3.discard(job_id)
    result["can_forge"] = False
    result["route"] = bundle.get("route")
    if result.get("status") == "thickness_unknown":
        miss = list(result.get("missing") or [runtime.role("ortho_mesh").secret or "FAL_KEY"])
        result["error"] = result.get("message")
        return apply_fsm(
            jobs_root,
            job_id,
            result,
            event="s3",
            missing=miss,
            stop_at="gate_b",
        )
    if result.get("ok") and result.get("ready_for_image_p1"):
        return apply_fsm(jobs_root, job_id, result, state="gate_c", event="s3", confirmed_c=False)
    return apply_fsm(jobs_root, job_id, result, state="s3", event="s3")


def handle_gate_c(*, jobs_root: Path, job_id: str) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    bundle = load_bundle_dict(jobs_root, job_id)
    if not (_can_confirm_c(bundle) or viewset_ready(jobs_root, job_id)):
        raise ValueError("还不能过门 C：需要闸门通过的正/侧/顶")
    gates = load_gates(jobs_root, job_id)
    gates["C"] = True
    gates["C_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_gates(jobs_root, job_id, gates)
    resp = bundle_response(bundle, gate_c=True)
    resp["can_confirm_c"] = True
    resp["can_forge"] = True
    resp["message"] = "过门 C 过了。可以开炉。"
    vs = load_viewset(jobs_root, job_id)
    if vs and vs.get("images"):
        resp["views"] = {
            slot: f"/jobs/{vs['images'][slot]}"
            for slot in ("front", "side", "top")
            if vs["images"].get(slot)
        }
    return apply_fsm(jobs_root, job_id, resp, state="gate_c", event="gate_c", confirmed_c=True)


def _artifact_path(jobs_root: Path, art: dict[str, Any]) -> Path:
    uri = str(art.get("uri") or "")
    path = (jobs_root / uri).resolve()
    path.relative_to(jobs_root.resolve())
    if not path.is_file():
        raise ValueError("规范三视图丢失，请重新收件")
    return path


def handle_forge(
    *,
    jobs_root: Path,
    job_id: str,
    resolution: int | None = None,
    symmetry: bool | None = None,
    color_denoise: bool = True,
) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    bundle = load_bundle_dict(jobs_root, job_id)
    if bundle.get("route") == "rejected":
        raise ValueError(_message_for(bundle))
    vs = load_viewset(jobs_root, job_id)
    vs_ok = bool(vs and vs.get("ready_for_image_p1") and (vs.get("gates") or {}).get("pass"))
    gates = load_gates(jobs_root, job_id)
    if not gates.get("C"):
        if vs_ok:
            raise ValueError("还不能开炉：请先确认三视（过门 C）")
        if bundle.get("route") == "research_then_concept":
            raise ValueError("还不能开炉：下一刀才出概念图，不会拿胡萝卜文法凑数")
        if bundle.get("route") == "concept_then_p1":
            raise ValueError("还不能开炉：先锁外观再出正交三视")
        raise ValueError("还不能开炉：请先确认三视（过门 C）")

    if vs_ok:
        images = vs.get("images") or {}
        front = (jobs_root / str(images.get("front") or "")).resolve()
        side = (jobs_root / str(images.get("side") or "")).resolve()
        top = (jobs_root / str(images.get("top") or "")).resolve()
        for p in (front, side, top):
            p.relative_to(jobs_root.resolve())
            if not p.is_file():
                raise ValueError("ViewSet 三视图丢失，请重跑 S3")
        size_t = tuple(int(x) for x in (vs.get("voxel_size") or []))
        if len(size_t) != 3:
            size_t = None
        if resolution is not None:
            r = max(12, min(64, int(resolution)))
            size_t = (r, r, r)
        elif (front.parent / "preview.glb").is_file():
            # Prefer recommended_res from concept_sheet.json (Style RAG), fallback to 24
            rec_res = 24
            sheet_path = jobs_root / job_id / "concept_sheet.json"
            if sheet_path.is_file():
                try:
                    sheet_data = json.loads(sheet_path.read_text(encoding="utf-8"))
                    raw_res = sheet_data.get("recommended_res")
                    if raw_res is not None:
                        rec_res = max(12, min(64, int(raw_res)))
                except (ValueError, TypeError, json.JSONDecodeError):
                    rec_res = 24
            size_t = (rec_res, rec_res, rec_res)
        views = {slot: f"/jobs/{images[slot]}" for slot in ("front", "side", "top")}
        apply_fsm(jobs_root, job_id, {}, state="s4", event="forge")
        return _execute_p1(
            jobs_root=jobs_root,
            job_id=job_id,
            bundle=bundle,
            front=front,
            side=side,
            top=top,
            size_t=size_t,
            views=views,
            symmetry=symmetry,
            color_denoise=color_denoise,
        )

    if bundle.get("route") == "research_then_concept":
        raise ValueError("还不能开炉：下一刀才出概念图，不会拿胡萝卜文法凑数")
    if bundle.get("route") == "concept_then_p1":
        raise ValueError("还不能开炉：先锁外观再出正交三视")
    if bundle.get("route") != "p1_ortho" or bundle.get("status") != "ready":
        raise ValueError("还不能开炉：需要合格正交三视并过门 C")

    by_slot: dict[str, dict[str, Any]] = {}
    for art in bundle.get("artifacts") or []:
        slot = (art.get("source") or {}).get("slot")
        if slot in {"front", "side", "top"}:
            by_slot[slot] = art
    if set(by_slot) != {"front", "side", "top"}:
        raise ValueError("收件包里没有齐的正/侧/顶")

    front = _artifact_path(jobs_root, by_slot["front"])
    side = _artifact_path(jobs_root, by_slot["side"])
    top = _artifact_path(jobs_root, by_slot["top"])
    intent = bundle.get("intent") or {}
    size = intent.get("size")
    size_t = tuple(int(x) for x in size) if size and len(size) == 3 else None
    views = {slot: f"/jobs/{by_slot[slot]['uri']}" for slot in ("front", "side", "top")}
    apply_fsm(jobs_root, job_id, {}, state="s4", event="forge")
    return _execute_p1(
        jobs_root=jobs_root,
        job_id=job_id,
        bundle=bundle,
        front=front,
        side=side,
        top=top,
        size_t=size_t,
        views=views,
        symmetry=symmetry,
        color_denoise=color_denoise,
    )


def _execute_p1(
    *,
    jobs_root: Path,
    job_id: str,
    bundle: dict[str, Any],
    front: Path,
    side: Path,
    top: Path,
    size_t: tuple[int, int, int] | None,
    views: dict[str, str],
    symmetry: bool | None = None,
    color_denoise: bool = True,
) -> dict[str, Any]:
    intent = bundle.get("intent") or {}
    job = normalize_job(
        text=intent.get("prompt") or "三视图开炉",
        seed=int(intent.get("seed") or 42),
        size=size_t,
        formats=["vox", "qb", "glb"],
        job_id=job_id,
        image_front=str(front),
        image_side=str(side),
        image_top=str(top),
        backend="image_p1",
    )
    if symmetry is not None:
        job.params.symmetry = bool(symmetry)
    setattr(job.params, "color_denoise", bool(color_denoise))
    result = execute(job, jobs_root / job_id)
    backend_used = result.get("generator_backend")
    if backend_used != "image_p1" or job.params.backend != "image_p1":
        raise ValueError("拒收：开炉必须走三视雕刻，不得走程序化主题")
    ok = bool(result["validate"]["ok"])
    iou = result.get("silhouette_iou")
    gates = load_gates(jobs_root, job_id)
    gates["D"] = ok
    gates["D_iou"] = iou
    write_gates(jobs_root, job_id, gates)
    qb_rel = f"{job_id}/{job_id}.qb"
    qb_path = jobs_root / job_id / f"{job_id}.qb"
    vox_path = jobs_root / job_id / f"{job_id}.vox"
    payload = {
        "ok": ok,
        "id": job_id,
        "filled": result["filled"],
        "size": result["size"],
        "backend": job.params.backend,
        "generator_backend": backend_used,
        "theme": job.params.theme,
        "glb": f"/jobs/{job_id}/{job_id}.glb",
        "qb": f"/jobs/{qb_rel}" if qb_path.is_file() else None,
        "vox": f"/jobs/{job_id}/{job_id}.vox" if vox_path.is_file() else None,
        "zip": f"/api/jobs/{job_id}/export.zip",
        "views": views,
        "validate": result["validate"],
        "silhouette_iou": iou,
        "gate_d": {
            "pass": ok,
            "iou": iou,
            "errors": list(result["validate"].get("errors") or []),
        },
        "can_forge": True,
        "can_confirm_c": True,
        "route": bundle.get("route"),
        "error": None if ok else "; ".join(result["validate"]["errors"]),
        "message": "过门 D 过了。可以改稿。" if ok else "过门 D 没过：" + "; ".join(result["validate"]["errors"]),
    }
    return apply_fsm(
        jobs_root,
        job_id,
        payload,
        state="done" if ok else "gate_d",
        event="gate_d",
        confirmed_c=True,
    )


def _restamp_revision(
    jobs_root: Path,
    job_id: str,
    result: dict[str, Any],
    classification: dict[str, Any],
    *,
    event: str,
    fallback: str,
    confirmed_c: bool | None = None,
) -> dict[str, Any]:
    nested = result.get("fsm") or {}
    miss = list(nested.get("missing") or result.get("missing") or [])
    return apply_fsm(
        jobs_root,
        job_id,
        result,
        state=nested.get("state") or fallback,
        event=event,
        missing=miss or None,
        stop_at=nested.get("stop_at"),
        confirmed_c=confirmed_c,
        revision=classification,
        block=bool(miss),
    )


def handle_revise(
    *,
    jobs_root: Path,
    job_id: str,
    text: str,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    runtime = runtime or load_runtime()
    fsm = load_fsm(jobs_root, job_id)
    if not fsm or fsm.get("state") not in {"gate_d", "done"}:
        raise ValueError("改稿只在过门 D 之后")
    if not (text or "").strip():
        raise ValueError("改稿要说一句改什么")
    classification = classify_revision(text, runtime)
    if classification.get("target") == "blocked":
        miss = list(classification.get("missing") or missing_secrets(runtime, "revise"))
        payload = {
            "ok": False,
            "id": job_id,
            "can_forge": True,
            "can_confirm_c": True,
            "revision": classification,
            "message": _missing_message(miss, "gate_d"),
            "error": _missing_message(miss, "gate_d"),
        }
        return apply_fsm(
            jobs_root,
            job_id,
            payload,
            state=fsm.get("state") or "gate_d",
            event="revise",
            missing=miss,
            stop_at="gate_d",
            block=False,
            revision=classification,
        )

    target = classification.get("target")
    fsm["revision"] = classification
    save_fsm(jobs_root, job_id, fsm)

    if target == "reject":
        payload = {
            "ok": False,
            "id": job_id,
            "can_forge": False,
            "revision": classification,
            "message": "拒收：改稿也不能做成房屋或酒馆。",
            "error": "拒收：改稿也不能做成房屋或酒馆。",
            "route": "rejected",
        }
        return apply_fsm(jobs_root, job_id, payload, state="rejected", event="revise", revision=classification)

    if target == "s4_op":
        result = handle_forge(jobs_root=jobs_root, job_id=job_id)
        result["revision"] = classification
        result["message"] = "改稿走 S4：同一份三视重跑 stylize。不会凭空长叶子，也不会走胡萝卜文法。"
        return _restamp_revision(jobs_root, job_id, result, classification, event="s4_op", fallback="done")

    if target == "s3_retry":
        fsm["s3_retries"] = int(fsm.get("s3_retries") or 0) + 1
        save_fsm(jobs_root, job_id, fsm)
        _clear_gates(jobs_root, job_id, "C", "D")
        _drop_volume_exports(jobs_root, job_id)
        result = handle_s3_run(jobs_root=jobs_root, job_id=job_id, runtime=runtime)
        result["revision"] = classification
        result["can_forge"] = False
        result["message"] = "改稿退回 S3：丢掉旧体积，重出三视。请再确认过门 C。"
        return _restamp_revision(
            jobs_root,
            job_id,
            result,
            classification,
            event="s3_retry",
            fallback="gate_c",
            confirmed_c=False,
        )

    if target == "s2_retry":
        fsm["s2_retries"] = int(fsm.get("s2_retries") or 0) + 1
        save_fsm(jobs_root, job_id, fsm)
        bundle = load_bundle_dict(jobs_root, job_id)
        intent = dict(bundle.get("intent") or {})
        intent["seed"] = int(intent.get("seed") or 42) + 1009 * int(fsm["s2_retries"])
        bundle["intent"] = intent
        _write_bundle(jobs_root, job_id, bundle)
        _clear_gates(jobs_root, job_id, "B", "C", "D")
        _drop_volume_exports(jobs_root, job_id)
        sheet = jobs_root / job_id / "concept_sheet.json"
        if sheet.is_file():
            sheet.replace(jobs_root / job_id / "concept_sheet.prev.json")
        result = handle_s2_run(jobs_root=jobs_root, job_id=job_id, runtime=runtime)
        result["revision"] = classification
        result["can_forge"] = False
        result["message"] = "改稿退回 S2：换候选。已接受的 PNG 不会被覆盖。"
        return _restamp_revision(
            jobs_root,
            job_id,
            result,
            classification,
            event="s2_retry",
            fallback="gate_b",
            confirmed_c=False,
        )

    raise ValueError(f"未知改稿目标: {target}")


def handle_turn(
    *,
    jobs_root: Path,
    payload: dict[str, Any],
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    runtime = runtime or load_runtime()
    raw_id = payload.get("id")
    text = str(payload.get("prompt") or payload.get("text") or "")
    if raw_id:
        job_id = safe_job_id(str(raw_id))
        fsm = load_fsm(jobs_root, job_id)
        if fsm and fsm.get("state") in {"gate_d", "done"}:
            return handle_revise(jobs_root=jobs_root, job_id=job_id, text=text, runtime=runtime)
        if fsm and fsm.get("state") not in {None, "rejected", "ingest"}:
            return _mid_pipeline_turn(jobs_root, job_id, fsm)
    return handle_ingest(jobs_root=jobs_root, payload=payload)


def _mid_pipeline_turn(jobs_root: Path, job_id: str, fsm: dict[str, Any]) -> dict[str, Any]:
    state = fsm.get("state")
    miss = list(fsm.get("missing") or [])
    if state == "blocked" and miss:
        msg = _missing_message(miss, str(fsm.get("stop_at") or "gate_a"))
        payload = {"ok": False, "id": job_id, "can_forge": False, "message": msg, "error": msg, "missing": miss}
        return apply_fsm(jobs_root, job_id, payload, state="blocked", event="turn", missing=miss, stop_at=fsm.get("stop_at"))
    notes = {
        "gate_a": "过门 A 还没答完。",
        "s2": "概念图这一刀还在跑。",
        "gate_b": "请先点选概念图（过门 B）。改稿只在过门 D 之后。",
        "s3": "正交三视这一刀还在跑。",
        "gate_c": "请先确认三视（过门 C），再开炉。改稿只在过门 D 之后。",
        "s4": "正在开炉。",
    }
    msg = notes.get(state, "这一刀还没到过门 D，不能改稿。")
    gates = load_gates(jobs_root, job_id)
    payload = {
        "ok": False,
        "id": job_id,
        "can_forge": bool(gates.get("C") and viewset_ready(jobs_root, job_id)),
        "can_confirm_c": bool(viewset_ready(jobs_root, job_id) or _can_confirm_c(load_bundle_dict(jobs_root, job_id))),
        "message": msg,
        "error": msg,
    }
    return apply_fsm(jobs_root, job_id, payload, state=state, event="turn")


def is_forbidden_job_path(rel: str) -> bool:
    norm = rel.replace("\\", "/").lower()
    parts = [p for p in norm.split("/") if p]
    if any(p.startswith(".") for p in parts):
        return True
    return "/ingest/raw/" in f"/{norm}/" or norm.startswith("ingest/raw/")


def _read_json_if(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _job_summary(jobs_root: Path, job_dir: Path) -> dict[str, Any]:
    job_id = job_dir.name
    bundle = _read_json_if(job_dir / "input_bundle.json") or {}
    fsm = _read_json_if(job_dir / "fsm.json") or {}
    s2 = _read_json_if(job_dir / "s2_state.json") or {}
    sheet = _read_json_if(job_dir / "concept_sheet.json") or {}
    vs = _read_json_if(job_dir / "views.json") or {}
    job_meta = _read_json_if(job_dir / f"{job_id}.job.json") or {}

    intent = bundle.get("intent") or {}
    prompt = str(intent.get("prompt") or (job_meta.get("job") or {}).get("text") or job_id)
    state = str(fsm.get("state") or ("done" if (job_dir / f"{job_id}.glb").is_file() else "ingest"))
    route = bundle.get("route") or s2.get("route") or "unknown"

    thumb: str | None = None
    if sheet.get("image_path"):
        thumb = f"/jobs/{str(sheet['image_path']).replace(chr(92), '/')}"
    elif s2.get("candidates"):
        first = s2["candidates"][0]
        if isinstance(first, dict) and first.get("url"):
            thumb = str(first["url"])
    elif (job_dir / "s3" / "front.png").is_file():
        thumb = f"/jobs/{job_id}/s3/front.png"

    qb_p = job_dir / f"{job_id}.qb"
    vox_p = job_dir / f"{job_id}.vox"
    glb_p = job_dir / f"{job_id}.glb"
    has_s4 = glb_p.is_file() or qb_p.is_file() or vox_p.is_file()
    has_s3 = bool(vs) or (job_dir / "s3" / "front.png").is_file()
    has_s2 = bool(s2.get("candidates"))

    v_meta = job_meta.get("volume_meta") or {}
    stylize_meta = v_meta.get("stylize") or {}
    size = ((job_meta.get("job") or {}).get("params") or {}).get("size")
    filled = stylize_meta.get("filled")

    mtime = job_dir.stat().st_mtime
    for fname in ("fsm.json", f"{job_id}.glb", "views.json", "s2_state.json", "input_bundle.json"):
        fp = job_dir / fname
        if fp.is_file():
            mtime = max(mtime, fp.stat().st_mtime)
    updated_at = str(fsm.get("updated_at") or datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    return {
        "id": job_id,
        "prompt": prompt,
        "state": state,
        "route": route,
        "updated_at": updated_at,
        "_mtime": mtime,
        "thumb": thumb,
        "has_s2": has_s2,
        "has_s3": has_s3,
        "has_s4": has_s4,
        "size": size,
        "filled": filled,
        "downloads": {
            "qb": f"/jobs/{job_id}/{job_id}.qb" if qb_p.is_file() else None,
            "vox": f"/jobs/{job_id}/{job_id}.vox" if vox_p.is_file() else None,
            "glb": f"/jobs/{job_id}/{job_id}.glb" if glb_p.is_file() else None,
            "zip": f"/api/jobs/{job_id}/export.zip" if (has_s4 or has_s3 or has_s2) else None,
        },
    }


def handle_list_jobs(*, jobs_root: Path, limit: int = 50) -> dict[str, Any]:
    jobs_root = Path(jobs_root)
    items: list[dict[str, Any]] = []
    if jobs_root.is_dir():
        for entry in jobs_root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            if not any(
                (entry / f).is_file()
                for f in ("input_bundle.json", "fsm.json", "s2_state.json", "views.json", f"{entry.name}.glb")
            ):
                continue
            items.append(_job_summary(jobs_root, entry))
    items.sort(key=lambda x: float(x.get("_mtime") or 0), reverse=True)
    trimmed = []
    for it in items[: max(1, min(200, int(limit)))]:
        it.pop("_mtime", None)
        trimmed.append(it)
    return {"ok": True, "jobs": trimmed}


def handle_get_job(*, jobs_root: Path, job_id: str) -> dict[str, Any]:
    job_id = safe_job_id(job_id)
    job_dir = Path(jobs_root) / job_id
    if not job_dir.is_dir():
        raise FileNotFoundError(f"job not found: {job_id}")
    summary = _job_summary(Path(jobs_root), job_dir)
    summary.pop("_mtime", None)

    bundle = _read_json_if(job_dir / "input_bundle.json") or {}
    fsm = _read_json_if(job_dir / "fsm.json") or {}
    s2 = _read_json_if(job_dir / "s2_state.json")
    sheet = _read_json_if(job_dir / "concept_sheet.json") or {}
    vs = _read_json_if(job_dir / "views.json")
    gates = load_gates(Path(jobs_root), job_id)
    job_meta = _read_json_if(job_dir / f"{job_id}.job.json") or {}

    intent = bundle.get("intent") or {}
    views_map: dict[str, str] | None = None
    if vs and isinstance(vs.get("images"), dict):
        imgs = vs["images"]
        if all(imgs.get(k) for k in ("front", "side", "top")):
            views_map = {k: f"/jobs/{str(imgs[k]).replace(chr(92), '/')}" for k in ("front", "side", "top")}
    elif all((job_dir / "s3" / f"{k}.png").is_file() for k in ("front", "side", "top")):
        views_map = {k: f"/jobs/{job_id}/s3/{k}.png" for k in ("front", "side", "top")}

    vs_ready = bool(vs and vs.get("ready_for_image_p1") and (vs.get("gates") or {}).get("pass"))
    can_confirm_c = bool(vs_ready or _can_confirm_c(bundle))
    can_forge = bool(gates.get("C") and can_confirm_c)

    v_meta = job_meta.get("volume_meta") or {}
    s4_payload = None
    if summary["has_s4"]:
        s4_payload = {
            "glb": summary["downloads"]["glb"],
            "qb": summary["downloads"]["qb"],
            "vox": summary["downloads"]["vox"],
            "zip": summary["downloads"]["zip"],
            "size": summary["size"],
            "filled": summary["filled"],
            "silhouette_iou": v_meta.get("silhouette_iou"),
            "polish": v_meta.get("polish"),
            "stylize": v_meta.get("stylize"),
        }

    return {
        "ok": True,
        "id": job_id,
        "prompt": summary["prompt"],
        "seed": int(intent.get("seed") or 42),
        "route": summary["route"],
        "fsm": fsm or {"state": summary["state"]},
        "can_confirm_c": can_confirm_c,
        "can_forge": can_forge,
        "s2": {
            "status": (s2 or {}).get("status"),
            "candidates": (s2 or {}).get("candidates") or [],
            "pick_id": (s2 or {}).get("pick_id") or sheet.get("pick_id") or gates.get("B_pick"),
            "recommended_res": sheet.get("recommended_res") or (s2 or {}).get("recommended_res"),
        }
        if s2
        else None,
        "s3": {
            "views": views_map,
            "ready_for_image_p1": vs_ready,
            "running": job_id in _RUNNING_S3,
        }
        if (views_map or (job_id in _RUNNING_S3))
        else None,
        "s3_running": job_id in _RUNNING_S3,
        "s4": s4_payload,
    }


def build_job_export_zip(*, jobs_root: Path, job_id: str) -> bytes:
    import io
    import zipfile

    job_id = safe_job_id(job_id)
    jobs_root = Path(jobs_root).resolve()
    job_dir = (jobs_root / job_id).resolve()
    job_dir.relative_to(jobs_root)
    if not job_dir.is_dir():
        raise FileNotFoundError(f"job not found: {job_id}")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname in (f"{job_id}.qb", f"{job_id}.vox", f"{job_id}.glb", f"{job_id}.job.json"):
            fp = job_dir / fname
            if fp.is_file():
                zf.write(fp, arcname=fname)
        for view in ("front.png", "side.png", "top.png"):
            vp = job_dir / "s3" / view
            if vp.is_file():
                zf.write(vp, arcname=f"s3/{view}")
        sheet = _read_json_if(job_dir / "concept_sheet.json") or {}
        if sheet.get("image_path"):
            cp = (jobs_root / str(sheet["image_path"])).resolve()
            try:
                cp.relative_to(jobs_root)
                if cp.is_file():
                    zf.write(cp, arcname="concept_locked.png")
            except ValueError:
                pass
    return buf.getvalue()
