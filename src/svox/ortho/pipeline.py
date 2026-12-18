"""S3: concept sheet or uploaded orthos → ViewSet. Never freeze a ¾ as front."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from svox.ortho.gates import score_viewset
from svox.ortho.pad import concept_alpha_ok, decode_rgba, downscale_nn, encode_png, pad_gray
from svox.ortho.quantize import palette_from_front, quantize_to_palette
from svox.runtime import Mesh3DRequest, MissingSecretError, Runtime
from svox.views import infer_grid_size, load_view_maps

SCHEMA = "svox.views.v1"


class S3Error(ValueError):
    pass


def load_viewset(jobs_root: Path, job_id: str) -> dict[str, Any] | None:
    path = Path(jobs_root) / job_id / "views.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def viewset_ready(jobs_root: Path, job_id: str) -> bool:
    vs = load_viewset(jobs_root, job_id)
    if not vs:
        return False
    return bool(vs.get("ready_for_image_p1") and (vs.get("gates") or {}).get("pass"))


def _three_uploaded(bundle: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    by: dict[str, dict[str, Any]] = {}
    for art in bundle.get("artifacts") or []:
        slot = (art.get("source") or {}).get("slot")
        if slot in {"front", "side", "top"} and (art.get("image") or {}).get("eligible_for_p1"):
            by[slot] = art
    if set(by) != {"front", "side", "top"}:
        return None
    return by


def _decide_source(bundle: dict[str, Any], sheet: dict[str, Any] | None) -> str:
    if _three_uploaded(bundle):
        return "uploaded"
    if sheet and sheet.get("pick_id") and sheet.get("image_path"):
        return "generated"
    skip = (sheet or {}).get("skip") or {}
    if skip.get("reason") == "ortho_views_present" and _three_uploaded(bundle):
        return "uploaded"
    raise S3Error("S3 没有已锁定的概念图，也没有合格正交三视")


def _write_pngs(out_dir: Path, images: dict[str, Image.Image]) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in ("front", "side", "top"):
        path = out_dir / f"{name}.png"
        tmp = path.with_suffix(".png.tmp")
        tmp.write_bytes(encode_png(images[name]))
        tmp.replace(path)
        paths[name] = path
    return paths


def _rel(jobs_root: Path, path: Path) -> str:
    return str(path.relative_to(jobs_root)).replace("\\", "/")


def run_s3(
    *,
    runtime: Runtime,
    jobs_root: str | Path,
    job_id: str,
    bundle: dict[str, Any],
    concept_sheet: dict[str, Any] | None = None,
) -> dict[str, Any]:
    jobs_root = Path(jobs_root)
    job_dir = jobs_root / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    source = _decide_source(bundle, concept_sheet)
    if source == "uploaded":
        payload = _run_uploaded(jobs_root=jobs_root, job_id=job_id, bundle=bundle)
    else:
        payload = _run_generated(
            runtime=runtime,
            jobs_root=jobs_root,
            job_id=job_id,
            bundle=bundle,
            sheet=concept_sheet or {},
        )
    payload.setdefault("can_forge", False)
    payload["id"] = job_id
    payload["source"] = source
    return payload


def _run_uploaded(*, jobs_root: Path, job_id: str, bundle: dict[str, Any]) -> dict[str, Any]:
    arts = _three_uploaded(bundle)
    if not arts:
        raise S3Error("上传路径需要合格正/侧/顶")
    images: dict[str, Image.Image] = {}
    for slot, art in arts.items():
        path = (jobs_root / str(art["uri"])).resolve()
        path.relative_to(jobs_root.resolve())
        images[slot] = downscale_nn(decode_rgba(path.read_bytes()))
    return _finish(
        jobs_root=jobs_root,
        job_id=job_id,
        images=images,
        source="uploaded",
        used_fal=False,
        model_id=None,
        concept_sha=None,
        message="用户三视已对齐校验，不调 fal。过门 C 确认后可开炉。",
    )


def _run_generated(
    *,
    runtime: Runtime,
    jobs_root: Path,
    job_id: str,
    bundle: dict[str, Any],
    sheet: dict[str, Any],
) -> dict[str, Any]:
    concept_rel = str(sheet.get("image_path") or "")
    concept_path = (jobs_root / concept_rel).resolve()
    concept_path.relative_to(jobs_root.resolve())
    if not concept_path.is_file():
        raise S3Error("概念图丢失，请重新点选过门 B")
    concept_bytes = concept_path.read_bytes()
    concept_sha = hashlib.sha256(concept_bytes).hexdigest()
    im = decode_rgba(concept_bytes)
    used_segment = False
    if not concept_alpha_ok(im) and runtime.config.mode != "mock":
        try:
            concept_bytes = runtime.segment("segment", concept_bytes)
            im = decode_rgba(concept_bytes)
            used_segment = True
        except MissingSecretError:
            pass
        except Exception:
            pass
    gray = pad_gray(im)
    gray_bytes = encode_png(gray)
    seed = int((bundle.get("intent") or {}).get("seed") or 42)

    mesh_secret = runtime.role("ortho_mesh").secret or "FAL_KEY"
    if runtime.config.mode == "prod":
        try:
            runtime.require_secret(runtime.role("ortho_mesh"))
        except MissingSecretError:
            return _thickness_unknown(
                jobs_root,
                job_id,
                f"缺 {mesh_secret}，侧顶厚度未定。概念图还在，不拿程序化主题凑。",
                missing=[mesh_secret],
            )

    mesh_result = None
    err = None
    for role_name in ("ortho_mesh", "ortho_mesh_fb"):
        try:
            mesh_result = runtime.mesh(role_name, Mesh3DRequest(image_png=gray_bytes, seed=seed))
            break
        except MissingSecretError:
            sec = runtime.role(role_name).secret or mesh_secret
            return _thickness_unknown(
                jobs_root,
                job_id,
                f"缺 {sec}，侧顶厚度未定。概念图还在，不拿程序化主题凑。",
                missing=[sec],
            )
        except Exception as exc:
            err = exc
            mesh_result = None
    if mesh_result is None:
        return {
            "ok": False,
            "status": "failed",
            "ready_for_image_p1": False,
            "can_confirm_c": False,
            "can_forge": False,
            "used_fal": runtime.config.mode == "prod",
            "message": f"图生三维失败，侧顶厚度未定。不改用文生图补三视。{err}",
            "views": None,
            "gates": {"pass": False, "failures": ["MESH_FAILED"], "warnings": []},
        }

    glb_rel = None
    if mesh_result.glb:
        glb_path = jobs_root / job_id / "s3" / "preview.glb"
        glb_path.parent.mkdir(parents=True, exist_ok=True)
        glb_path.write_bytes(mesh_result.glb)
        glb_rel = _rel(jobs_root, glb_path)

    views_im = _images_from_mesh(mesh_result)
    front_bytes = encode_png(views_im["front"])
    front_sha = hashlib.sha256(front_bytes).hexdigest()
    if front_sha == concept_sha or _looks_like_concept(views_im["front"], im):
        return {
            "ok": False,
            "status": "failed",
            "ready_for_image_p1": False,
            "can_confirm_c": False,
            "can_forge": False,
            "used_fal": runtime.config.mode == "prod",
            "message": "拒绝把 ¾ 概念图当正视冻住。",
            "views": None,
            "gates": {"pass": False, "failures": ["CONCEPT_AS_FRONT"], "warnings": []},
        }

    payload = _finish(
        jobs_root=jobs_root,
        job_id=job_id,
        images=views_im,
        source="generated",
        used_fal=runtime.config.mode == "prod",
        model_id=mesh_result.model_id,
        concept_sha=concept_sha,
        message="正交三视从同一份网格渲出。过门 C 确认后可开炉。还没有用 ¾ 当正视。",
        extra={"segmented": used_segment, "preview_glb": glb_rel},
    )
    payload["concept_sha256"] = concept_sha
    payload["front_sha256"] = hashlib.sha256(
        (jobs_root / job_id / "s3" / "front.png").read_bytes()
    ).hexdigest()
    return payload


def _images_from_mesh(result: Any) -> dict[str, Image.Image]:
    pngs = result.view_pngs or {}
    if all(pngs.get(k) for k in ("front", "side", "top")):
        return {k: downscale_nn(decode_rgba(pngs[k])) for k in ("front", "side", "top")}
    if result.glb:
        from svox.ortho.render import RenderError, render_views

        try:
            rendered = render_views(result.glb, size=256)
        except RenderError as exc:
            raise S3Error(str(exc)) from exc
        return {k: downscale_nn(rendered[k]) for k in ("front", "side", "top")}
    raise S3Error("RENDER_FAILED：没有网格也没有三张正交图")


def _looks_like_concept(front: Image.Image, concept: Image.Image) -> bool:
    import numpy as np

    fa = np.asarray(front.convert("RGBA"))
    if front.size == concept.size:
        ca = np.asarray(concept.convert("RGBA"))
        if fa.shape == ca.shape and np.array_equal(fa, ca):
            return True
    small = np.asarray(concept.resize(front.size, Image.Resampling.NEAREST).convert("RGBA"))
    if fa.shape != small.shape:
        return False
    occ = fa[..., 3] >= 16
    if not np.any(occ):
        return False
    same = float(np.mean(np.all(fa[occ, :3] == small[occ, :3], axis=1)))
    return same > 0.92


def _finish(
    *,
    jobs_root: Path,
    job_id: str,
    images: dict[str, Image.Image],
    source: str,
    used_fal: bool,
    model_id: str | None,
    concept_sha: str | None,
    message: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    palette = palette_from_front(images["front"])
    locked = {
        name: quantize_to_palette(images[name], palette) for name in ("front", "side", "top")
    }
    s3_dir = jobs_root / job_id / "s3"
    paths = _write_pngs(s3_dir, locked)
    try:
        size = infer_grid_size(paths["front"], paths["side"], paths["top"])
    except ValueError as exc:
        viewset = {
            "schema": SCHEMA,
            "source": source,
            "images": {k: _rel(jobs_root, p) for k, p in paths.items()},
            "voxel_size": None,
            "axis_mapping": {"world": "X-right Y-up Z-forward", "visible_face_at": "z=0"},
            "ambiguity": "visual_hull_superset",
            "gates": {"pass": False, "warnings": [], "failures": ["AXIS", str(exc)]},
            "ready_for_image_p1": False,
        }
        _write_viewset(jobs_root, job_id, viewset)
        return {
            "ok": False,
            "status": "failed",
            "ready_for_image_p1": False,
            "can_confirm_c": False,
            "can_forge": False,
            "used_fal": used_fal,
            "views": {k: f"/jobs/{_rel(jobs_root, p)}" for k, p in paths.items()},
            "gates": viewset["gates"],
            "viewset": viewset,
            "message": "三视轴对不上，不能开炉。",
        }

    maps = load_view_maps(paths["front"], paths["side"], paths["top"], size)
    gates = score_viewset(maps, source=source)
    ready = bool(gates["pass"])
    viewset = {
        "schema": SCHEMA,
        "source": source,
        "images": {k: _rel(jobs_root, p) for k, p in paths.items()},
        "voxel_size": [int(size[0]), int(size[1]), int(size[2])],
        "axis_mapping": {"world": "X-right Y-up Z-forward", "visible_face_at": "z=0"},
        "ambiguity": "visual_hull_superset",
        "gates": gates,
        "ready_for_image_p1": ready,
        "palette": [list(c) for c in palette],
        "model_id": model_id,
        "concept_sha256": concept_sha,
        "used_fal": used_fal,
        "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if extra:
        viewset.update(extra)
    _write_viewset(jobs_root, job_id, viewset)
    status = "ready" if ready else "failed"
    msg = message if ready else "三视闸门没过，不能确认开炉。侧顶若空就是厚度未定。"
    return {
        "ok": ready,
        "status": status,
        "ready_for_image_p1": ready,
        "can_confirm_c": ready,
        "can_forge": False,
        "used_fal": used_fal,
        "views": {k: f"/jobs/{_rel(jobs_root, p)}" for k, p in paths.items()},
        "voxel_size": viewset["voxel_size"],
        "gates": gates,
        "viewset": viewset,
        "message": msg,
    }


def _write_viewset(jobs_root: Path, job_id: str, viewset: dict[str, Any]) -> None:
    path = jobs_root / job_id / "views.json"
    path.write_text(json.dumps(viewset, ensure_ascii=False, indent=2), encoding="utf-8")


def _thickness_unknown(
    jobs_root: Path,
    job_id: str,
    message: str,
    *,
    missing: list[str] | None = None,
) -> dict[str, Any]:
    viewset = {
        "schema": SCHEMA,
        "source": "generated",
        "images": {"front": None, "side": None, "top": None},
        "voxel_size": None,
        "axis_mapping": {"world": "X-right Y-up Z-forward", "visible_face_at": "z=0"},
        "ambiguity": "visual_hull_superset",
        "gates": {"pass": False, "warnings": [], "failures": ["MODEL_MISSING"]},
        "ready_for_image_p1": False,
        "status": "thickness_unknown",
    }
    _write_viewset(jobs_root, job_id, viewset)
    return {
        "ok": False,
        "status": "thickness_unknown",
        "ready_for_image_p1": False,
        "can_confirm_c": False,
        "can_forge": False,
        "used_fal": False,
        "views": None,
        "gates": viewset["gates"],
        "viewset": viewset,
        "missing": list(missing or ["FAL_KEY"]),
        "message": message,
    }
