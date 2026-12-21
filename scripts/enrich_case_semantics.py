"""Multi-model VLM semantic enricher & benchmark tool for `case_library/`.

Reads `case_library/index.jsonl`, sends each case's 2x2 orthographic contact sheet
(`views/sheet.png` — fallback to `preview.png` / `icon.png`) plus geometry/color
metadata to a selectable vision model preset (`configs/vlm_semantic.yaml`) or custom
endpoint, and supports:
  - `--list-presets`  : inspect configured models & whether env keys are set (never prints secrets)
  - `--pilot`         : reproducible 20-case cross-category set for apples-to-apples model comparison
  - `--eval-only`     : save predictions & latencies to `case_library/evals/<tag>.json` without editing the library
  - `--diff-reports`  : build a side-by-side Markdown table comparing two or more saved eval reports
  - `--refresh-style-refs`: re-export sanitized `configs/style_refs.v1.json` after writing back

Supports both OpenAI-compatible `/chat/completions` and Anthropic native `/messages`.

Examples:
    # 1) Check presets and env key readiness
    python scripts/enrich_case_semantics.py --list-presets

    # 2) Dry-run the fixed 20-case pilot set
    python scripts/enrich_case_semantics.py --pilot --dry-run

    # 3) Compare two models on the exact same 20 cases without touching main library
    python scripts/enrich_case_semantics.py --preset anthropic_claude --pilot --eval-only
    python scripts/enrich_case_semantics.py --preset dashscope_qwen --pilot --eval-only
    python scripts/enrich_case_semantics.py --diff-reports case_library/evals/*.json

    # 4) Custom endpoint / model / key env override
    python scripts/enrich_case_semantics.py --provider openai \\
        --base-url "https://your-endpoint/v1" \\
        --model "your-vision-model" \\
        --api-key-env MY_API_KEY \\
        --pilot --eval-only

    # 5) Commit chosen model back to case_library and refresh configs/style_refs.v1.json
    python scripts/enrich_case_semantics.py --preset dashscope_qwen --pilot --refresh-style-refs
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DEFAULT_CONFIG = Path("configs/vlm_semantic.yaml")
DEFAULT_EVAL_DIR = Path("case_library/evals")

SYSTEM_PROMPT = (
    "You are an expert 3D voxel game asset analyst. "
    "You will receive a 2x2 contact sheet showing ISO (3/4), FRONT, SIDE, and TOP views of a voxel model "
    "(or a single icon/preview image), plus structured metadata (English name, category, material tags, "
    "voxel bounding box, palette hex, matrix part names). "
    "Special rule for `humans_hair` (hairstyles, beards, brows, chops): solid purple/magenta hues on the hair "
    "are recolorable tint masks that get dyed dynamically in-game — do NOT describe the hair as literally purple. "
    "Focus instead on hairstyle silhouette, volume, parting, bangs, buns/braids, beard shape, and any non-hair "
    "accessories (e.g. cyan ribbons or clips). "
    "Return ONLY valid JSON with these keys:\n"
    "- summary_zh: concise Chinese semantic description of what it is, its shape/structure, and contents/colors "
    "(e.g. '一个带两侧厚提手的浅木编织篮子，里面装着收获的带绿叶紫色芜青')\n"
    "- summary_en: concise English visual description without any game titles or filenames\n"
    "- parts: list of 2-5 chunky volume descriptions in English (e.g. ['woven wooden bowl', 'thick side handles', 'purple turnips with green leaves'])\n"
    "- keywords: list of 6-14 bilingual Chinese/English search keywords\n"
    "- style_tags: list of 3-8 short snake_case visual style tags\n"
    "Do NOT mention official game names, file paths, URLs, or `.qb`/`.png` extensions."
)


def load_presets_config(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    if not path.is_file():
        return {"presets": {}, "pilot_quota": {"food": 6, "plants": 5, "furniture": 5, "humans_hair": 4}}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {"presets": {}}


def _get_env_any_scope(name: str) -> str:
    val = os.environ.get(name)
    if val:
        return val.strip()
    if os.name == "nt" and name:
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
                reg_val, _ = winreg.QueryValueEx(key, name)
                if isinstance(reg_val, str) and reg_val.strip():
                    return reg_val.strip()
        except OSError:
            pass
    return ""


def resolve_endpoint(args: argparse.Namespace, cfg: dict[str, Any]) -> dict[str, Any]:
    presets = cfg.get("presets") or {}
    preset_name = args.preset or os.environ.get("VLM_PRESET") or cfg.get("default_preset") or "custom"
    preset = dict(presets.get(preset_name) or {})

    provider = (args.provider or os.environ.get("VLM_PROVIDER") or preset.get("provider") or "openai").strip().lower()
    base_url = (args.base_url or os.environ.get("VLM_BASE_URL") or preset.get("base_url") or "").strip()
    model = (args.model or os.environ.get("VLM_MODEL") or preset.get("model") or "").strip()
    api_key_env = (args.api_key_env or preset.get("api_key_env") or "VLM_API_KEY").strip()
    require_key = bool(preset.get("require_api_key", True))
    timeout_s = int(args.timeout or preset.get("timeout_s") or 60)
    max_tokens = int(args.max_tokens or preset.get("max_tokens") or 4096)
    reasoning_effort = (
        args.reasoning_effort
        or os.environ.get("VLM_REASONING_EFFORT")
        or str(preset.get("reasoning_effort") or "")
    ).strip().lower()
    if reasoning_effort in {"", "none", "off", "default"}:
        reasoning_effort = ""

    if args.api_key:
        api_key = args.api_key.strip()
    else:
        api_key = (
            _get_env_any_scope(api_key_env)
            or (_get_env_any_scope("VLM_API_KEY") if preset_name == "custom" else "")
        ).strip()

    return {
        "preset": preset_name,
        "provider": provider,
        "base_url": base_url.rstrip("/"),
        "model": model,
        "api_key_env": api_key_env,
        "api_key": api_key,
        "require_api_key": require_key,
        "timeout_s": timeout_s,
        "max_tokens": max_tokens,
        "reasoning_effort": reasoning_effort,
    }


def select_image_path(library: Path, rec: dict[str, Any], prefer_sheet: bool = True) -> tuple[Path | None, str]:
    files = rec.get("files") or {}
    views = files.get("views") or {}
    candidates: list[tuple[str, str | None]] = []
    if prefer_sheet:
        candidates.append(("sheet", views.get("sheet")))
    if rec.get("shared_icon") or not files.get("icon_png"):
        candidates.extend([("preview", files.get("preview_png")), ("icon", files.get("icon_png"))])
    else:
        candidates.extend([("icon", files.get("icon_png")), ("preview", files.get("preview_png"))])
    candidates.append(("iso", views.get("iso")))

    for kind, rel in candidates:
        if rel:
            p = library / rel
            if p.is_file():
                return p, kind
    return None, "none"


def select_pilot_indices(records: list[dict[str, Any]], quota: dict[str, int]) -> list[int]:
    """Select a deterministic, diverse pilot set across categories for fair model comparisons."""
    out: list[int] = []
    for cat, need in quota.items():
        pool = [
            i
            for i, r in enumerate(records)
            if r.get("category") == cat and (r.get("files") or {}).get("dir")
        ]
        # Prefer iconic/named items, then evenly spread across the category
        pool.sort(
            key=lambda i: (
                0 if records[i].get("has_icon") else 1,
                0 if (records[i].get("semantics") or {}).get("name_en") else 1,
                records[i].get("id") or "",
            )
        )
        # Always include turnip_basket if available in food
        picked: list[int] = []
        if cat == "food":
            for i in pool:
                if records[i].get("case_id") == "turnip_basket":
                    picked.append(i)
                    break
        if len(pool) <= need:
            for i in pool:
                if i not in picked:
                    picked.append(i)
        else:
            step = max(1, len(pool) // max(1, need))
            cursor = 0
            while len(picked) < need and cursor < len(pool):
                cand = pool[cursor]
                if cand not in picked:
                    picked.append(cand)
                cursor += step
            for i in pool:
                if len(picked) >= need:
                    break
                if i not in picked:
                    picked.append(i)
        out.extend(picked[:need])
    return out


def _encode_png_b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _parse_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
        raw = re.sub(r"\s*```$", "", raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"Model did not return JSON: {raw[:200]}")
    return json.loads(raw[start : end + 1])


def build_openai_request(
    *,
    base_url: str,
    api_key: str,
    model: str,
    user_payload: dict[str, Any],
    image_path: Path | None,
    max_tokens: int = 4096,
    reasoning_effort: str = "",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    url = base_url.rstrip("/") + "/chat/completions"
    content: list[dict[str, Any]] = [
        {"type": "text", "text": json.dumps(user_payload, ensure_ascii=False)}
    ]
    if image_path and image_path.is_file():
        b64 = _encode_png_b64(image_path)
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
    headers = {"Content-Type": "application/json", "User-Agent": "HearthVox/0.1"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
    }
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    return url, headers, body


def build_anthropic_request(
    *,
    base_url: str,
    api_key: str,
    model: str,
    user_payload: dict[str, Any],
    image_path: Path | None,
    max_tokens: int = 4096,
    reasoning_effort: str = "",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    url = base_url.rstrip("/") + "/messages"
    content: list[dict[str, Any]] = []
    if image_path and image_path.is_file():
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": _encode_png_b64(image_path),
                },
            }
        )
    content.append({"type": "text", "text": json.dumps(user_payload, ensure_ascii=False)})
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "HearthVox/0.1",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": content}],
    }
    budget_map = {"minimal": 1024, "low": 1024, "medium": 2048, "high": 4096}
    if reasoning_effort in budget_map:
        body["thinking"] = {"type": "enabled", "budget_tokens": budget_map[reasoning_effort]}
    return url, headers, body


def _call_vlm(
    *,
    endpoint: dict[str, Any],
    user_payload: dict[str, Any],
    image_path: Path | None,
) -> dict[str, Any]:
    provider = endpoint["provider"]
    if provider == "anthropic":
        url, headers, body = build_anthropic_request(
            base_url=endpoint["base_url"],
            api_key=endpoint["api_key"],
            model=endpoint["model"],
            user_payload=user_payload,
            image_path=image_path,
            max_tokens=endpoint.get("max_tokens", 4096),
            reasoning_effort=endpoint.get("reasoning_effort", ""),
        )
    else:
        url, headers, body = build_openai_request(
            base_url=endpoint["base_url"],
            api_key=endpoint["api_key"],
            model=endpoint["model"],
            user_payload=user_payload,
            image_path=image_path,
            max_tokens=endpoint.get("max_tokens", 4096),
            reasoning_effort=endpoint.get("reasoning_effort", ""),
        )

    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=endpoint["timeout_s"]) as resp:
        raw = json.loads(resp.read().decode("utf-8"))

    if provider == "anthropic":
        blocks = raw.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
    else:
        content = raw["choices"][0]["message"]["content"]
        if isinstance(content, list):
            text = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        else:
            text = str(content)
    return _parse_json_object(text)


def _merge_keywords(existing: list[str], extra: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in list(extra) + list(existing):
        if not isinstance(item, str):
            continue
        t = item.strip().lower()
        if not t or t in seen:
            continue
        if any(bad in t for bad in ("stonehearth", ".qb", ".png", "http")):
            continue
        seen.add(t)
        out.append(t)
    return out[:36]


def _slug_tag(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", s).strip("_") or "model"


def _list_presets(cfg: dict[str, Any]) -> int:
    presets = cfg.get("presets") or {}
    ant_base = (os.environ.get("ANTHROPIC_BASE_URL") or "").lower()
    print("Available presets (configs/vlm_semantic.yaml):")
    for name, info in presets.items():
        env_name = info.get("api_key_env") or "VLM_API_KEY"
        is_set = bool(_get_env_any_scope(env_name))
        req = info.get("require_api_key", True)
        if name == "anthropic_claude" and is_set and ant_base and "anthropic.com" not in ant_base:
            status = f"KEY SET (note: ANTHROPIC_BASE_URL -> {ant_base})"
        else:
            status = "KEY SET" if is_set else ("NO KEY NEEDED" if not req else f"MISSING {env_name}")
        print(f"  - {name:18s} | {info.get('provider','openai'):9s} | {info.get('model') or '(unset)':26s} | {status}")
        if info.get("note"):
            print(f"      {info['note']}")
    return 0


def diff_reports(report_paths: list[Path], out_md: Path) -> Path:
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in report_paths]
    labels = [f"{r.get('preset','?')}/{r.get('model','?')}" for r in reports]
    all_ids: list[str] = []
    seen: set[str] = set()
    maps: list[dict[str, dict[str, Any]]] = []
    for r in reports:
        m = {}
        for item in r.get("items") or []:
            cid = item["id"]
            m[cid] = item
            if cid not in seen:
                seen.add(cid)
                all_ids.append(cid)
        maps.append(m)

    lines = [
        "# 视觉模型语义标注横向对比",
        "",
        "| 模型 | 成功 / 总数 | 平均耗时 (ms) |",
        "| --- | ---: | ---: |",
    ]
    for label, r in zip(labels, reports):
        items = r.get("items") or []
        oks = [it for it in items if it.get("ok")]
        avg_ms = int(round(sum(it.get("latency_ms", 0) for it in oks) / max(1, len(oks))))
        lines.append(f"| `{label}` | {len(oks)} / {len(items)} | {avg_ms} |")

    lines.extend(["", "| Case ID | " + " | ".join(f"`{lb}`" for lb in labels) + " |"])
    lines.append("| --- | " + " | ".join("---" for _ in labels) + " |")
    for cid in all_ids:
        cols = []
        for m in maps:
            it = m.get(cid)
            if not it:
                cols.append("—")
            elif not it.get("ok"):
                cols.append(f"ERR: {str(it.get('error',''))[:50]}")
            else:
                res = it.get("result") or {}
                zh = str(res.get("summary_zh") or "").replace("|", "/").replace("\n", " ")
                ms = it.get("latency_ms", 0)
                cols.append(f"{zh} *({ms}ms)*")
        lines.append(f"| `{cid}` | " + " | ".join(cols) + " |")

    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_md


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-model VLM semantic enricher & comparison tool.")
    parser.add_argument("--config", default=DEFAULT_CONFIG, type=Path, help="YAML presets config path")
    parser.add_argument("--list-presets", action="store_true", help="List presets and env key status")
    parser.add_argument("--diff-reports", nargs="+", type=Path, help="Compare saved eval JSON reports into Markdown")
    parser.add_argument("--diff-out", default=DEFAULT_EVAL_DIR / "compare.md", type=Path, help="Markdown output path for --diff-reports")

    parser.add_argument("--library", default=Path("case_library"), type=Path, help="Path to case_library dir")
    parser.add_argument("--preset", default="", help="Preset name from configs/vlm_semantic.yaml")
    parser.add_argument("--provider", default="", choices=["", "openai", "anthropic"], help="Override protocol")
    parser.add_argument("--base-url", default="", help="Override API base URL")
    parser.add_argument("--model", default="", help="Override model name")
    parser.add_argument("--api-key-env", default="", help="Override env var name holding API key")
    parser.add_argument("--api-key", default="", help="Optional API key passed directly (prefer env var instead)")
    parser.add_argument("--timeout", type=int, default=0, help="HTTP timeout in seconds")
    parser.add_argument("--max-tokens", type=int, default=0, help="Max output tokens (default 4096 so reasoning models do not truncate)")
    parser.add_argument(
        "--reasoning-effort",
        default="",
        choices=["", "none", "minimal", "low", "medium", "high"],
        help="Optional reasoning/thinking strength (e.g. medium)",
    )

    parser.add_argument("--pilot", action="store_true", help="Use fixed 20-case cross-category pilot set")
    parser.add_argument("--domain", default="", help="Comma-separated domains filter")
    parser.add_argument("--category", default="", help="Comma-separated categories filter")
    parser.add_argument("--single-image", action="store_true", help="Prefer icon/preview instead of 2x2 views/sheet.png")
    parser.add_argument("--overwrite", action="store_true", help="Re-process even if summary_zh already exists")
    parser.add_argument("--limit", type=int, default=20, help="Max cases (ignored when --pilot is set unless smaller)")
    parser.add_argument("--workers", type=int, default=1, help="Concurrent worker threads (e.g. 4-6 for faster batch runs)")
    parser.add_argument("--flush-every", type=int, default=10, help="Flush index.jsonl every N updated cases (default 10)")
    parser.add_argument("--eval-only", action="store_true", help="Save eval JSON report without modifying case_library")
    parser.add_argument("--report-out", type=Path, default=None, help="Custom eval report JSON output path")
    parser.add_argument("--dry-run", action="store_true", help="Preview selected cases and image types without calling API")
    parser.add_argument("--refresh-style-refs", action="store_true", help="Re-export configs/style_refs.v1.json after write-back")
    parser.add_argument("--style-refs", default=Path("configs/style_refs.v1.json"), type=Path)
    args = parser.parse_args()

    cfg = load_presets_config(args.config)
    if args.list_presets:
        return _list_presets(cfg)

    if args.diff_reports:
        paths = [p for p in args.diff_reports if p.is_file()]
        if not paths:
            print("No matching report JSON files found.", file=sys.stderr)
            return 1
        out_md = diff_reports(paths, args.diff_out)
        print(f"Wrote comparison table ({len(paths)} reports) -> {out_md}")
        return 0

    index_path = args.library / "index.jsonl"
    if not index_path.is_file():
        print(f"index.jsonl not found: {index_path}", file=sys.stderr)
        return 1

    records = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.pilot:
        quota = cfg.get("pilot_quota") or {"food": 6, "plants": 5, "furniture": 5, "humans_hair": 4}
        selected_idx = select_pilot_indices(records, quota)
    else:
        dom_filter = {d.strip() for d in args.domain.split(",") if d.strip()}
        cat_filter = {c.strip() for c in args.category.split(",") if c.strip()}
        selected_idx = []
        for i, rec in enumerate(records):
            if dom_filter and rec.get("domain") not in dom_filter:
                continue
            if cat_filter and rec.get("category") not in cat_filter:
                continue
            sem = rec.get("semantics") or {}
            if not args.overwrite and not args.eval_only and sem.get("summary_zh"):
                continue
            selected_idx.append(i)
            if args.limit > 0 and len(selected_idx) >= args.limit:
                break

    endpoint = resolve_endpoint(args, cfg)
    print(
        f"Selected {len(selected_idx)} cases | preset={endpoint['preset']} | "
        f"provider={endpoint['provider']} | model={endpoint['model'] or '(unset)'} | "
        f"reasoning={endpoint['reasoning_effort'] or 'default'} | max_tokens={endpoint['max_tokens']} | "
        f"workers={max(1, args.workers)} | eval_only={args.eval_only} | dry_run={args.dry_run}"
    )

    if args.dry_run:
        for i in selected_idx:
            r = records[i]
            img_p, img_kind = select_image_path(args.library, r, prefer_sheet=not args.single_image)
            print(f"  - {r['id']:52s} | img={img_kind:7s} | name={r['semantics'].get('name_en')}")
        return 0

    if not endpoint["base_url"] or not endpoint["model"]:
        print(
            "Missing base_url or model. Use --preset <name>, or pass --base-url and --model, "
            "or set VLM_BASE_URL and VLM_MODEL. Run --list-presets to see options.",
            file=sys.stderr,
        )
        return 2
    if endpoint["require_api_key"] and not endpoint["api_key"]:
        print(
            f"Missing API key in env '{endpoint['api_key_env']}'. Set it or pass --api-key-env / --api-key.",
            file=sys.stderr,
        )
        return 2

    report_path = args.report_out or (
        DEFAULT_EVAL_DIR / f"{_slug_tag(endpoint['preset'])}_{_slug_tag(endpoint['model'])}.json"
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    workers = max(1, int(args.workers))
    flush_every = max(1, int(args.flush_every))
    total = len(selected_idx)
    io_lock = threading.Lock()
    eval_by_pos: dict[int, dict[str, Any]] = {}
    updated = 0
    failed = 0
    done_count = 0

    def _atomic_write_text(path: Path, text: str) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    def _flush_index() -> None:
        lines = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"
        _atomic_write_text(index_path, lines)

    def _flush_report() -> None:
        ordered = [eval_by_pos[pos] for pos in sorted(eval_by_pos)]
        report = {
            "preset": endpoint["preset"],
            "provider": endpoint["provider"],
            "model": endpoint["model"],
            "pilot": bool(args.pilot),
            "eval_only": bool(args.eval_only),
            "total": len(ordered),
            "ok": sum(1 for it in ordered if it["ok"]),
            "failed": sum(1 for it in ordered if not it["ok"]),
            "items": ordered,
        }
        _atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2))

    def _apply_result(rec: dict[str, Any], res: dict[str, Any]) -> None:
        sem = rec["semantics"]
        if isinstance(res.get("summary_zh"), str) and res["summary_zh"].strip():
            sem["summary_zh"] = res["summary_zh"].strip()
        if isinstance(res.get("summary_en"), str) and res["summary_en"].strip():
            sem["summary_en"] = res["summary_en"].strip()
        if isinstance(res.get("parts"), list) and res["parts"]:
            sem["parts"] = [str(p).strip()[:80] for p in res["parts"][:6] if str(p).strip()]
        if isinstance(res.get("keywords"), list) and res["keywords"]:
            sem["keywords"] = _merge_keywords(sem.get("keywords") or [], res["keywords"])
        if isinstance(res.get("style_tags"), list) and res["style_tags"]:
            existing_st = list(rec["style"].get("style_tags") or [])
            for t in res["style_tags"][:8]:
                ts = str(t).strip().lower().replace(" ", "_")
                if ts and ts not in existing_st:
                    existing_st.append(ts)
            rec["style"]["style_tags"] = existing_st[:16]
        sem["semantic_source"] = f"vlm:{endpoint['model']}"

    def _run_one(pos: int, rec_idx: int) -> None:
        nonlocal updated, failed, done_count
        rec = records[rec_idx]
        files = rec.get("files") or {}
        img_path, img_kind = select_image_path(args.library, rec, prefer_sheet=not args.single_image)
        payload: dict[str, Any] = {
            "name_en": rec["semantics"].get("name_en"),
            "desc_en": rec["semantics"].get("desc_en"),
            "category": rec.get("category"),
            "material_tags": rec["semantics"].get("material_tags") or [],
            "bbox_xyz": rec["geometry"].get("bbox_xyz"),
            "matrix_names": rec["geometry"].get("matrix_names") or [],
            "palette_hex": rec["style"].get("palette_hex") or [],
            "image_type": img_kind,
        }
        if rec.get("category") == "humans_hair":
            payload["color_note"] = (
                "Purple/magenta tones on this hair/beard asset are dynamic tint masks; "
                "describe the structure, shape, and non-hair accessories instead of naming it purple."
            )
        t0 = time.time()
        try:
            res = _call_vlm(endpoint=endpoint, user_payload=payload, image_path=img_path)
            latency_ms = int(round((time.time() - t0) * 1000))
            with io_lock:
                done_count += 1
                eval_by_pos[pos] = {"id": rec["id"], "ok": True, "image_type": img_kind, "latency_ms": latency_ms, "result": res}
                if not args.eval_only:
                    _apply_result(rec, res)
                    meta_path = args.library / files["dir"] / "meta.json"
                    _atomic_write_text(meta_path, json.dumps(rec, ensure_ascii=False, indent=2))
                    updated += 1
                    if updated % flush_every == 0:
                        _flush_index()
                _flush_report()
                print(f"[{done_count}/{total}] OK ({latency_ms}ms) {rec['id']} -> {res.get('summary_zh')}", flush=True)
        except urllib.error.HTTPError as exc:
            latency_ms = int(round((time.time() - t0) * 1000))
            detail = ""
            try:
                body_txt = exc.read().decode("utf-8", errors="replace").strip()
                if body_txt:
                    detail = f" | {body_txt[:300]}"
            except Exception:
                pass
            err_msg = f"HTTP {exc.code}: {exc.reason}{detail}"
            with io_lock:
                done_count += 1
                failed += 1
                eval_by_pos[pos] = {"id": rec["id"], "ok": False, "image_type": img_kind, "latency_ms": latency_ms, "error": err_msg}
                _flush_report()
                print(f"[{done_count}/{total}] ERR ({latency_ms}ms) {rec['id']}: {err_msg}", file=sys.stderr, flush=True)
        except (urllib.error.URLError, ValueError, KeyError, json.JSONDecodeError) as exc:
            latency_ms = int(round((time.time() - t0) * 1000))
            err_msg = str(exc)
            with io_lock:
                done_count += 1
                failed += 1
                eval_by_pos[pos] = {"id": rec["id"], "ok": False, "image_type": img_kind, "latency_ms": latency_ms, "error": err_msg}
                _flush_report()
                print(f"[{done_count}/{total}] ERR ({latency_ms}ms) {rec['id']}: {err_msg}", file=sys.stderr, flush=True)

    try:
        if workers == 1:
            for pos, rec_idx in enumerate(selected_idx):
                _run_one(pos, rec_idx)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_run_one, pos, rec_idx) for pos, rec_idx in enumerate(selected_idx)]
                for fut in as_completed(futs):
                    fut.result()
    except KeyboardInterrupt:
        print("\nInterrupted! Flushing completed progress...", file=sys.stderr, flush=True)
    finally:
        with io_lock:
            _flush_report()
            if not args.eval_only and updated > 0:
                _flush_index()

    print(f"Saved report -> {report_path}")
    if not args.eval_only and updated > 0 and args.refresh_style_refs:
        from build_case_library import _export_style_refs

        _export_style_refs(records, args.style_refs)
        print(f"Refreshed {args.style_refs}")

    ok_count = sum(1 for it in eval_by_pos.values() if it["ok"])
    print(f"Done: ok={ok_count}, failed={failed}, updated_library={updated}")
    return 0 if (failed == 0 and len(eval_by_pos) == total) else 1


if __name__ == "__main__":
    raise SystemExit(main())
