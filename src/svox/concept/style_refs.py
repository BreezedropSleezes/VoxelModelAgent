"""Lightweight local Style RAG & gentle palette harmonization.

Reads sanitized `configs/style_refs.v1.json` (zero binary assets, zero official
filenames/URLs/game names). Gracefully falls back when the file is missing.
"""

from __future__ import annotations

import colorsys
import json
import re
from pathlib import Path
from typing import Any

_DEFAULT_PATH = Path(__file__).resolve().parents[3] / "configs" / "style_refs.v1.json"

_CACHE: dict[str, dict[str, Any]] = {}

_CAT_ALIASES = {
    "item": "food",
    "food": "food",
    "plant": "plant",
    "plants": "plant",
    "crop": "plant",
    "crops": "plant",
    "prop": "prop",
    "container": "prop",
    "decoration": "prop",
    "furniture": "furniture",
    "tool": "tool",
    "weapon": "tool",
    "armor": "armor",
    "animal": "animal",
    "critter": "animal",
    "pet": "animal",
    "character": "character",
    "human": "character",
}

_ZH_TO_CAT_HINT = {
    "食物": "food",
    "汤": "food",
    "炖菜": "food",
    "碗": "food",
    "面包": "food",
    "蛋糕": "food",
    "派": "food",
    "芜青": "food",
    "浆果": "food",
    "胡萝卜": "plant",
    "南瓜": "plant",
    "植物": "plant",
    "花": "plant",
    "树": "plant",
    "草": "plant",
    "灌木": "plant",
    "凳": "furniture",
    "椅": "furniture",
    "桌": "furniture",
    "床": "furniture",
    "架": "furniture",
    "家具": "furniture",
    "篮": "prop",
    "箱": "prop",
    "桶": "prop",
    "罐": "prop",
    "灯": "prop",
    "斧": "tool",
    "剑": "tool",
    "锤": "tool",
    "镐": "tool",
    "锄": "tool",
    "头盔": "armor",
    "盔甲": "armor",
    "盾": "armor",
    "兔": "animal",
    "羊": "animal",
    "鹿": "animal",
    "狐": "animal",
    "动物": "animal",
    "猫": "animal",
    "犬": "animal",
    "狗": "animal",
    "人": "character",
    "头发": "character",
    "发型": "character",
    "胡子": "character",
    "服装": "character",
}

_FALLBACK_DATA: dict[str, Any] = {
    "schema": "svox.style_refs.v1",
    "palette_guidelines": {
        "saturation_range": [0.18, 0.68],
        "value_range": [0.22, 0.88],
        "typical_colors": [4, 9],
        "style_notes": (
            "Low-to-medium saturation earthy woods, muted foliage greens, "
            "warm terracotta/ochre accents, minimal pure black/white."
        ),
    },
    "categories": {},
    "archetypes": [],
}


def clear_style_refs_cache() -> None:
    _CACHE.clear()


def load_style_refs(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else _DEFAULT_PATH
    key = str(target.resolve())
    if key in _CACHE:
        return _CACHE[key]
    if not target.is_file():
        return dict(_FALLBACK_DATA)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return dict(_FALLBACK_DATA)
        _CACHE[key] = data
        return data
    except Exception:
        return dict(_FALLBACK_DATA)


def _tokenize(text: str) -> set[str]:
    low = (text or "").lower()
    out = {t for t in re.split(r"[^a-z0-9\u4e00-\u9fff]+", low) if len(t) >= 2}
    # Also include 2-char CJK n-grams for Chinese substring recall (e.g. "一篮青菜" → "青菜", "木头餐碗" → "餐碗")
    for seg in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(seg) >= 2:
            out.add(seg)
            for i in range(len(seg) - 1):
                out.add(seg[i : i + 2])
    return out


def _resolve_style_category(prompt: str, category: str | None, available: dict[str, Any]) -> str:
    if category:
        mapped = _CAT_ALIASES.get(category.lower().strip(), category.lower().strip())
        if mapped in available:
            return mapped
    p = prompt or ""
    pl = p.lower()
    for zh, cat in _ZH_TO_CAT_HINT.items():
        if zh in p and (not available or cat in available):
            return cat
    for token in ("pumpkin", "carrot", "flower", "tree", "plant", "bush"):
        if token in pl and (not available or "plant" in available):
            return "plant"
    for token in ("stew", "soup", "bread", "bowl", "food", "berry", "turnip"):
        if token in pl and (not available or "food" in available):
            return "food"
    for token in ("chair", "table", "bed", "bench", "stool", "furniture"):
        if token in pl and (not available or "furniture" in available):
            return "furniture"
    for token in ("basket", "crate", "chest", "barrel", "lamp", "lantern"):
        if token in pl and (not available or "prop" in available):
            return "prop"
    for token in ("sword", "axe", "hammer", "pickaxe", "tool"):
        if token in pl and (not available or "tool" in available):
            return "tool"
    for token in ("rabbit", "fox", "deer", "sheep", "animal"):
        if token in pl and (not available or "animal" in available):
            return "animal"
    for token in ("hair", "beard", "human", "outfit", "character"):
        if token in pl and (not available or "character" in available):
            return "character"
    return "prop" if "prop" in available else (next(iter(available.keys()), "prop"))


def _sanitize_text(text: str) -> str:
    s = re.sub(r"https?://\S+", "", text or "", flags=re.I)
    s = re.sub(r"stonehearth", "", s, flags=re.I)
    s = re.sub(r"\.(qb|vox|png)\b", "", s, flags=re.I)
    return s.strip()


def retrieve_style_hints(
    prompt: str,
    category: str | None = None,
    *,
    k: int = 3,
    path: Path | None = None,
) -> dict[str, Any]:
    """Retrieve sanitized Top-K style hints for S2 planner and style_brief."""
    data = load_style_refs(path)
    cats = data.get("categories") or {}
    archetypes = data.get("archetypes") or []
    guidelines = data.get("palette_guidelines") or _FALLBACK_DATA["palette_guidelines"]

    style_cat = _resolve_style_category(prompt, category, cats)
    cat_info = cats.get(style_cat) or {}

    q_tokens = _tokenize(prompt)
    scored: list[tuple[float, dict[str, Any]]] = []
    for arch in archetypes:
        if not isinstance(arch, dict):
            continue
        tags = [str(t).lower() for t in (arch.get("tags") or [])]
        tag_tokens = set(tags)
        overlap = len(q_tokens & tag_tokens)
        substr = 0
        pl = (prompt or "").lower()
        for t in tags:
            if len(t) >= 2 and t in pl:
                substr += 1
        cat_bonus = 1.5 if arch.get("category") == style_cat else 0.0
        score = overlap * 2.0 + substr * 1.2 + cat_bonus
        if score > 0:
            scored.append((score, arch))
    scored.sort(key=lambda pair: -pair[0])
    top = [item for _, item in scored[: max(1, int(k))]]

    ref_palettes: list[list[str]] = []
    ref_masses: list[list[str]] = []
    for arch in top:
        pal = [c for c in (arch.get("palette_hex") or []) if isinstance(c, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", c)]
        if pal:
            ref_palettes.append(pal[:6])
        mp = [_sanitize_text(str(m)) for m in (arch.get("mass_pattern") or []) if str(m).strip()]
        if mp:
            ref_masses.append(mp[:4])

    sig_pal = [
        c for c in (cat_info.get("signature_palette") or []) if isinstance(c, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", c)
    ]
    if not ref_palettes and sig_pal:
        ref_palettes.append(sig_pal[:6])

    raw_res = cat_info.get("recommended_res")
    if not raw_res and top:
        raw_res = top[0].get("recommended_res")
    try:
        rec_res = int(raw_res or 24)
    except (TypeError, ValueError):
        rec_res = 24
    rec_res = max(16, min(48, rec_res))

    return {
        "category": style_cat,
        "recommended_res": rec_res,
        "aspect_hint": _sanitize_text(str(cat_info.get("aspect_hint") or "chunky readable silhouette")),
        "typical_colors": list(cat_info.get("typical_colors") or guidelines.get("typical_colors") or [4, 9]),
        "signature_palette": sig_pal[:6],
        "reference_palettes": ref_palettes[:k],
        "reference_mass_patterns": ref_masses[:k],
        "style_notes": _sanitize_text(str(guidelines.get("style_notes") or _FALLBACK_DATA["palette_guidelines"]["style_notes"])),
    }


def harmonize_palette(
    colors: list[tuple[int, int, int]],
    *,
    max_sat: float = 0.88,
    min_val: float = 0.14,
) -> list[tuple[int, int, int]]:
    """Gently pull extreme neon saturation or dead pure-black colors back into stylized voxel gamut
    without shifting hue or altering already-natural muted colors.
    """
    out: list[tuple[int, int, int]] = []
    for r, g, b in colors:
        rr = max(0, min(255, int(r)))
        gg = max(0, min(255, int(g)))
        bb = max(0, min(255, int(b)))
        h, s, v = colorsys.rgb_to_hsv(rr / 255.0, gg / 255.0, bb / 255.0)
        changed = False
        if s > max_sat:
            # Pull extreme neon (e.g. S=1.0) down softly toward 0.72 while keeping hue identical
            s = min(0.72, max_sat - (s - max_sat))
            changed = True
        if v < min_val:
            v = min_val
            changed = True
        if changed:
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            out.append((int(round(nr * 255)), int(round(ng * 255)), int(round(nb * 255))))
        else:
            out.append((rr, gg, bb))
    return out
