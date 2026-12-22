"""S2 tools. generate_concept never sees ephemeral ids or pixels in planner messages."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from svox.concept.gate import explain_codes, score_candidate
from svox.concept.paint import decode_rgba, encode_png, fit_square, key_magenta, mock_concept_png
from svox.concept.prompt import (
    CATEGORY_DEFAULTS,
    NEGATIVE,
    VIEWPOINT,
    fill_prompt,
    guess_category,
    painter_prompt,
)
from svox.concept.session import EphemeralStore
from svox.concept.style_refs import harmonize_palette, retrieve_style_hints
from svox.runtime import ChatRequest, ImageGenRequest, Runtime
from svox.stylize.wu import delta_e76
import numpy as np

SEARCH_DENY = re.compile(r"(stonehearth|\.qb\b|qubicle|asset\s*rip)", re.I)
PRIVATE_HOST = re.compile(
    r"^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.|0\.|\[::1\])",
    re.I,
)
BLOCKED_DOMAINS = frozenset(
    {
        "stonehearth.net",
        "discourse.stonehearth.net",
        "radiant-entertainment.com",
    }
)


class ToolError(ValueError):
    pass


class ConceptTools:
    def __init__(self, *, runtime: Runtime, jobs_root: Path, job_id: str, bundle: dict[str, Any]) -> None:
        self.runtime = runtime
        self.jobs_root = Path(jobs_root)
        self.job_id = job_id
        self.bundle = bundle
        self.ephemeral = EphemeralStore()
        self.search_urls: list[str] = []
        self.search_calls = 0
        self.fetch_calls = 0
        self.paint_rounds = 0
        self.asks = 0
        self.brief: dict[str, Any] | None = None
        self.candidates: list[dict[str, Any]] = []
        self.describes: dict[str, dict[str, Any]] = {}
        intent = bundle.get("intent") or {}
        self.seed = int(intent.get("seed") or 42)
        self.prompt = str(intent.get("prompt") or "")
        self.category = guess_category(self.prompt, intent.get("category_hint"))
        self.bundle_id = str(bundle.get("bundle_id") or job_id)
        self.concepts_dir = self.jobs_root / job_id / "concepts" / self.bundle_id
        self.refs: list[dict[str, Any]] = []

    def dispatch(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        fn = {
            "web_search": self.web_search,
            "fetch_image": self.fetch_image,
            "vision_describe": self.vision_describe,
            "palette_extract": self.palette_extract,
            "style_brief": self.style_brief,
            "generate_concept": self.generate_concept,
            "ask_user": self.ask_user,
            "reject_building": self.reject_building,
        }.get(name)
        if fn is None:
            raise ToolError(f"unknown tool {name}")
        arguments = dict(arguments or {})
        if name == "generate_concept":
            blob = json.dumps(arguments, ensure_ascii=False)
            if "eph_" in blob or "ephemeral_id" in blob:
                raise ToolError("ephemeral_id cannot be passed to generate_concept")
        accepted = {k: v for k, v in arguments.items() if k in inspect.signature(fn).parameters}
        return fn(**accepted)

    def web_search(self, query: str = "", k: int = 6) -> dict[str, Any]:
        if self.search_calls >= 1:
            return {"results": [], "note": "search already used this turn"}
        self.search_calls += 1
        q = (query or "")[:120]
        if SEARCH_DENY.search(q):
            q = re.sub(SEARCH_DENY, "standalone object", q)
            if SEARCH_DENY.search(q):
                return {"results": []}
        try:
            hits = self.runtime.search(q, k=max(1, min(8, int(k))))
        except Exception:
            hits = []
        out = []
        self.search_urls = []
        for hit in hits:
            url = hit.image_url or hit.url
            if not url or not url.startswith("https://"):
                continue
            host = urlparse(url).hostname or ""
            if host in BLOCKED_DOMAINS or PRIVATE_HOST.search(host):
                continue
            self.search_urls.append(url)
            out.append(
                {
                    "title": hit.title,
                    "url": hit.url,
                    "snippet": hit.snippet,
                    "domain": hit.domain,
                }
            )
        return {"results": out}

    def fetch_image(self, url: str = "", max_bytes: int = 4_000_000) -> dict[str, Any]:
        if self.fetch_calls >= 3:
            raise ToolError("fetch_image limit 3")
        if url not in self.search_urls:
            raise ToolError("url was not returned by this turn's web_search")
        if not url.startswith("https://"):
            raise ToolError("only https")
        host = urlparse(url).hostname or ""
        if PRIVATE_HOST.search(host) or host in BLOCKED_DOMAINS:
            raise ToolError("blocked host")
        self.fetch_calls += 1
        png = self._download_or_mock(url, max_bytes=max_bytes)
        im = decode_rgba(png)
        im.thumbnail((768, 768))
        blob = encode_png(im)
        item = self.ephemeral.put(blob, url=url, width=im.size[0], height=im.size[1])
        self.refs.append({"role": "material", "url": url, "sha256": item.sha256, "retained": False})
        return {
            "ephemeral_id": item.eid,
            "sha256": item.sha256,
            "width": item.width,
            "height": item.height,
            "mime": "image/png",
            "expires_at": item.expires_at,
        }

    def _download_or_mock(self, url: str, *, max_bytes: int) -> bytes:
        if self.runtime.config.mode == "mock":
            return mock_concept_png(self.seed, subject=self.prompt or "carrot")
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": "HearthVox/0.1"})
        with urllib.request.urlopen(req, timeout=8) as res:
            ctype = (res.headers.get("Content-Type") or "").lower()
            if "image" not in ctype:
                raise ToolError("not an image")
            data = res.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ToolError("image too large")
        return data

    def _load_source(self, source: dict[str, Any] | None) -> tuple[str, Image.Image]:
        source = source or {}
        if source.get("ephemeral_id"):
            item = self.ephemeral.get(str(source["ephemeral_id"]))
            if not item:
                raise ToolError("ephemeral expired")
            return "eph", decode_rgba(item.png)
        if source.get("candidate_id"):
            cid = str(source["candidate_id"])
            for cand in self.candidates:
                if cand["id"] == cid:
                    return "cand", decode_rgba((self.concepts_dir / f"{cid}.png").read_bytes())
            raise ToolError("unknown candidate")
        if source.get("artifact_id"):
            for art in self.bundle.get("artifacts") or []:
                if art.get("id") == source["artifact_id"] and art.get("uri"):
                    path = (self.jobs_root / art["uri"]).resolve()
                    path.relative_to(self.jobs_root.resolve())
                    return "art", decode_rgba(path.read_bytes())
            raise ToolError("unknown artifact")
        raise ToolError("source required")

    def vision_describe(self, source: dict[str, Any] | None = None) -> dict[str, Any]:
        kind, im = self._load_source(source)
        if self.runtime.config.mode == "mock":
            desc = {
                "object": self.brief["subject"] if self.brief else (self.prompt or "carrot"),
                "parts": [m["name"] for m in (self.brief or {}).get("masses") or []],
                "materials": [],
                "silhouette": "chunky",
                "viewpoint": "three_quarter",
                "held_item": None,
                "background": "magenta_key",
                "palette_words": [],
                "flags": [],
                "confidence": 0.8,
            }
        else:
            desc = self._vision_llm(im)
        key = None
        if source:
            key = source.get("candidate_id") or source.get("ephemeral_id") or source.get("artifact_id")
        if key:
            self.describes[str(key)] = desc
        return desc

    def _vision_llm(self, im: Image.Image) -> dict[str, Any]:
        # Pixels stay in this request, never in planner messages.
        from svox.concept.paint import encode_png as enc

        thumb = enc(im.resize((256, 256)))
        resp = self.runtime.chat(
            "vision",
            ChatRequest(
                messages=[
                    {
                        "role": "user",
                        "content": (
                            "Describe this game-prop concept as JSON with keys "
                            "object,parts,materials,silhouette,viewpoint,held_item,background,"
                            "palette_words,flags,confidence. flags subset: "
                            "building,multi_object,photo,screenshot,text,cropped,empty."
                        ),
                    }
                ],
                images=[thumb],
            ),
        )
        text = resp.text or "{}"
        try:
            data = json.loads(text[text.find("{") : text.rfind("}") + 1])
        except Exception:
            data = {"object": self.prompt, "flags": [], "confidence": 0.4, "viewpoint": "unknown"}
        return data

    def palette_extract(self, source: dict[str, Any] | None = None, k: int = 6) -> dict[str, Any]:
        _, im = self._load_source(source)
        arr = np.asarray(im.convert("RGBA"))
        a = arr[..., 3]
        rgb = arr[..., :3]
        occ = a >= 16
        # drop near-white / near-black bg
        luma = rgb.astype(np.int16).sum(axis=-1)
        occ &= (luma > 30) & (luma < 750)
        pix = rgb[occ]
        if pix.size == 0:
            return {"colors": [], "background_rgb": [255, 0, 255]}
        k = max(4, min(8, int(k)))
        uniq, counts = np.unique(pix.reshape(-1, 3), axis=0, return_counts=True)
        order = np.argsort(-counts)
        colors: list[dict[str, Any]] = []
        used: list[np.ndarray] = []
        total = int(counts.sum())
        for idx in order:
            color = uniq[idx]
            if used and float(np.min(delta_e76(np.stack(used), np.broadcast_to(color, (len(used), 3))))) < 12:
                continue
            used.append(color)
            colors.append({"rgb": [int(c) for c in color], "ratio": float(counts[idx] / total)})
            if len(colors) >= k:
                break
        return {"colors": colors, "background_rgb": [255, 0, 255]}

    @staticmethod
    def _parse_rgb(item: Any) -> tuple[int, int, int] | None:
        if isinstance(item, str):
            s = item.strip().lstrip("#")
            if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
                return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
            return None
        if isinstance(item, dict):
            item = item.get("rgb") or item.get("hex")
            return ConceptTools._parse_rgb(item)
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            try:
                r, g, b = int(item[0]), int(item[1]), int(item[2])
                if 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255:
                    return (r, g, b)
            except (TypeError, ValueError):
                return None
        return None

    def style_brief(
        self,
        text: str | None = None,
        subject: str | None = None,
        masses: list[Any] | None = None,
        colors: list[Any] | None = None,
        captions: list[Any] | None = None,
        palettes: list[Any] | None = None,
        assumption: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        del captions
        raw_text = (text or self.prompt or "").strip()
        cat = guess_category(subject or raw_text, category or self.category)
        base = dict(CATEGORY_DEFAULTS[cat])
        if "胡萝卜" in raw_text or "carrot" in raw_text.lower():
            base = dict(CATEGORY_DEFAULTS["plant"])
            cat = "plant"
        hints = retrieve_style_hints(subject or raw_text, cat)
        palette = list(base["palette"])
        if not (colors or palettes) and hints.get("signature_palette"):
            sig_parsed = [rgb for rgb in (self._parse_rgb(c) for c in hints["signature_palette"]) if rgb is not None]
            if sig_parsed:
                palette = sig_parsed[:8]
        if colors:
            parsed = [rgb for rgb in (self._parse_rgb(c) for c in colors) if rgb is not None]
            if parsed:
                palette = harmonize_palette(parsed[:8])
        elif palettes:
            extra = []
            for block in palettes:
                for item in block.get("colors") or []:
                    rgb = self._parse_rgb(item)
                    if rgb is not None:
                        extra.append(rgb)
            if extra:
                palette = harmonize_palette(extra[:8])

        chosen_subject = str(base["subject"])
        if subject and subject.strip():
            chosen_subject = subject.strip()[:80]
        elif raw_text:
            chosen_subject = raw_text[:80]
        if ("胡萝卜" in raw_text or "carrot" in raw_text.lower()) and not subject:
            chosen_subject = "carrot with leafy top"
            cat = "plant"
            base = dict(CATEGORY_DEFAULTS["plant"])
            palette = list(base["palette"]) if not (colors or palettes) else palette

        chosen_masses: list[dict[str, Any]] = []
        if masses:
            for idx, m in enumerate(masses[:4]):
                if isinstance(m, str) and m.strip():
                    chosen_masses.append({"name": f"part_{idx + 1}", "shape": m.strip()[:60]})
                elif isinstance(m, dict) and (m.get("shape") or m.get("name")):
                    chosen_masses.append(
                        {
                            "name": str(m.get("name") or f"part_{idx + 1}")[:30],
                            "shape": str(m.get("shape") or m.get("name"))[:60],
                            **({"colors": m["colors"]} if m.get("colors") else {}),
                        }
                    )
        if not chosen_masses:
            chosen_masses = list(base["masses"])

        assume = assumption or str(base["assumption"])
        prompt = fill_prompt(chosen_subject, chosen_masses, palette)
        brief = {
            "subject": chosen_subject,
            "category": cat,
            "recommended_res": int(hints.get("recommended_res") or 24),
            "assumption": assume,
            "masses": chosen_masses,
            "palette": [{"rgb": list(c)} for c in palette],
            "viewpoint": dict(VIEWPOINT),
            "omit": [],
            "prompt": prompt,
            "negative": NEGATIVE,
            "forks": [],
        }
        if "http" in brief["prompt"].lower():
            raise ToolError("style_brief prompt must not contain URLs")
        self.brief = brief
        self.category = cat
        return brief

    def generate_concept(
        self,
        mode: str = "t2i",
        prompt: str | None = None,
        negative: str | None = None,
        palette: list[Any] | None = None,
        seeds: list[int] | None = None,
        n: int = 4,
        model_id: str | None = None,
        user_artifact_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if mode != "t2i":
            return {"ok": False, "code": "NOT_IN_MVP", "candidates": []}
        for item in user_artifact_ids or []:
            if str(item).startswith("eph_"):
                raise ToolError("ephemeral_id cannot be passed to generate_concept")
        if self.paint_rounds >= 2:
            raise ToolError("paint budget 2 rounds")
        if not self.brief:
            raise ToolError("style_brief required before generate_concept")
        n = max(1, min(4, int(n)))
        base_seed = self.seed
        seed_list = list(seeds) if seeds else [base_seed + i + 10 * self.paint_rounds for i in range(n)]
        seed_list = seed_list[:n]
        positive = prompt or self.brief["prompt"]
        if "http://" in positive or "https://" in positive:
            raise ToolError("painter prompt must not contain URLs")
        neg = negative or self.brief.get("negative") or NEGATIVE
        full = painter_prompt(positive, neg)
        pal = palette or [tuple(p["rgb"]) for p in self.brief.get("palette") or []]
        colors = [tuple(int(x) for x in c) for c in pal if c][:8]
        self.concepts_dir.mkdir(parents=True, exist_ok=True)
        self.paint_rounds += 1
        round_n = self.paint_rounds

        def one(seed: int) -> dict[str, Any]:
            if self.runtime.config.mode == "mock":
                png = mock_concept_png(seed, subject=self.brief["subject"] if self.brief else self.prompt)
                model = self.runtime.role("painter").model
            else:
                req = ImageGenRequest(
                    prompt=full,
                    seed=seed,
                    size="1024x1024",
                    n=1,
                    colors=colors,
                    background=(255, 0, 255),
                    negative_prompt=neg,
                    subject=self.brief["subject"] if self.brief else self.prompt,
                )
                try:
                    result = self.runtime.paint("painter", req)
                except Exception:
                    result = self.runtime.paint("painter_fast", req)
                png = result.png
                model = result.model_id
            im = key_magenta(fit_square(decode_rgba(png)))
            desc = {
                "object": self.brief["subject"] if self.brief else self.prompt,
                "flags": [],
                "viewpoint": "three_quarter",
            }
            gate = score_candidate(im, describe=desc, subject=self.brief["subject"] if self.brief else "")
            cid = "cnd_" + hashlib.sha256(f"{self.bundle_id}:{seed}:{round_n}".encode()).hexdigest()[:10]
            png_bytes = encode_png(im)
            png_path = self.concepts_dir / f"{cid}.png"
            tmp = png_path.with_suffix(".png.tmp")
            tmp.write_bytes(png_bytes)
            sidecar = {
                "schema": "concept_sidecar/1",
                "id": cid,
                "bundle_id": self.bundle_id,
                "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "layout": "single",
                "image": {
                    "path": str(png_path.relative_to(self.jobs_root)).replace("\\", "/"),
                    "mime": "image/png",
                    "width": 1024,
                    "height": 1024,
                    "color_type": "rgba8",
                    "sha256": hashlib.sha256(png_bytes).hexdigest(),
                    "background_policy": "magenta_key",
                    "key_rgb": [255, 0, 255],
                    "key_tolerance": 8,
                },
                "prompt": full,
                "negative": neg,
                "reasoning": {
                    "subject": self.brief["subject"] if self.brief else self.prompt,
                    "category": self.category,
                    "recommended_res": (self.brief or {}).get("recommended_res"),
                    "assumption": (self.brief or {}).get("assumption"),
                    "masses": (self.brief or {}).get("masses"),
                    "viewpoint": VIEWPOINT,
                },
                "palette": (self.brief or {}).get("palette"),
                "seed": seed,
                "model": {
                    "provider": self.runtime.role("painter").provider,
                    "id": model_id or model,
                    "snapshot": model_id or model,
                    "upsampling": False,
                    "quality": None,
                },
                "planner": {
                    "id": self.runtime.role("planner").model,
                    "brief_sha256": hashlib.sha256(
                        json.dumps(self.brief, sort_keys=True, ensure_ascii=False).encode()
                    ).hexdigest(),
                },
                "refs": [dict(r, retained=False) for r in self.refs],
                "user_images": [],
                "round": round_n,
                "gate": {
                    "hard_pass": gate["hard_pass"],
                    "codes": gate["codes"],
                    "metrics": gate["metrics"],
                },
            }
            side_tmp = png_path.with_suffix(".json.tmp")
            side_tmp.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(png_path)
            side_tmp.replace(png_path.with_suffix(".json"))
            return {
                "id": cid,
                "path": sidecar["image"]["path"],
                "sha256": sidecar["image"]["sha256"],
                "seed": seed,
                "model": sidecar["model"]["id"],
                "metrics": gate["metrics"],
                "codes": gate["codes"],
                "reasons": explain_codes(gate["codes"], gate["metrics"]),
                "hard_pass": gate["hard_pass"],
                "score": gate["score"],
                "assumption": (self.brief or {}).get("assumption"),
            }

        out: list[dict[str, Any]] = []
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=min(4, n)) as pool:
            futs = [pool.submit(one, s) for s in seed_list]
            for fut in as_completed(futs):
                try:
                    out.append(fut.result())
                except Exception as exc:
                    errors.append(str(exc))
        if not out:
            raise ToolError(f"生图失败: {errors[0] if errors else '未知错误'}")
        out.sort(key=lambda c: (-float(c.get("score") or 0), int(c.get("seed") or 0)))
        self.candidates.extend(out)
        res: dict[str, Any] = {"candidates": out}
        if errors:
            res["errors"] = errors
        return res

    def ask_user(self, question: str = "", options: list[str] | None = None, why: str = "") -> dict[str, Any]:
        self.asks += 1
        if self.asks > 2:
            raise ToolError("ask_user limit 2")
        opts = list(options or [])[:4]
        if len(opts) < 2:
            opts = ["是独立道具", "取消"]
        return {"status": "ask", "question": question, "options": opts, "why": why}

    def reject_building(self, code: str = "BUILDING_REJECTED", reason: str = "", evidence: str = "") -> dict[str, Any]:
        return {"ok": False, "code": code, "reason": reason, "evidence": evidence}

    def purge_research(self) -> None:
        self.ephemeral.clear()
