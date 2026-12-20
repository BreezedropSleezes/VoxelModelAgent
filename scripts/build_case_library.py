"""Build a structured, tiered multimodal Case Library from a local Stonehearth folder
and export a sanitized statistical style projection (configs/style_refs.v1.json).

Usage:
    python scripts/build_case_library.py \
        --input "E:\\Unity_Learn\\ML-Agents-Demo\\StoneHearth-Scripts-Reference\\stonehearth" \
        --output case_library \
        --style-refs configs/style_refs.v1.json

Notes:
  - Copies paired assets (.qb + .png + optional variants) into `case_library/cases/<domain>/<category>/<case_id>/`
    for local inspection, RAG, and future LoRA / fine-tuning workflows.
  - `case_library/` MUST remain in `.gitignore` so official binaries are never committed.
  - `configs/style_refs.v1.json` contains ONLY sanitized statistics, palettes, and generic
    mass patterns (no file paths, no official entity filenames, no game names).
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
import re
import shutil
import struct
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

# Ensure repository `src/` is importable when run directly
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from svox.stylize.wu import wu_palette  # noqa: E402

SCHEMA_CASE = "svox.case.v1"
SCHEMA_STYLE_REFS = "svox.style_refs.v1"

RES_BUCKETS = (16, 20, 24, 28, 32, 40, 48, 64)
SKIP_FILENAME_TOKENS = ("_ghost", "_iconic")
SKIP_CATEGORIES = frozenset({"test", "presence", "nav_grid", "gizmos", "manipulation", "subjects"})
NOISE_PATH_TOKENS = ("prototypes_", "cheat_", "_fist", "_teeth", "default_object", "placeholder")
BUILDING_KEYWORDS = (
    "house",
    "wall",
    "roof",
    "terrain",
    "floor",
    "castle",
    "tower",
    "tavern",
    "bridge",
    "road",
    "landmark",
    "foundation",
    "building",
    "column_wall",
    "window_frame",
)

# Common English → Chinese keyword seeds for zero-cost retrieval indexing
ZH_KEYWORDS: dict[str, list[str]] = {
    "turnip": ["芜青", "萝卜", "菜", "蔬菜"],
    "carrot": ["胡萝卜", "萝卜", "蔬菜"],
    "pumpkin": ["南瓜", "瓜", "蔬菜"],
    "berry": ["浆果", "果子", "水果"],
    "berries": ["浆果", "果子", "水果"],
    "apple": ["苹果", "水果"],
    "bread": ["面包", "食物"],
    "stew": ["炖菜", "汤", "食物"],
    "soup": ["汤", "炖菜", "食物"],
    "egg": ["鸡蛋", "蛋", "食物"],
    "bacon": ["培根", "肉", "食物"],
    "pie": ["派", "馅饼", "甜点"],
    "cake": ["蛋糕", "甜点"],
    "corn": ["玉米", "蔬菜"],
    "wheat": ["小麦", "麦子", "作物"],
    "silkweed": ["丝草", "植物"],
    "flower": ["花", "花朵", "植物"],
    "bush": ["灌木", "植物"],
    "cactus": ["仙人掌", "植物"],
    "tree": ["树", "树木"],
    "oak": ["橡树", "树"],
    "pine": ["松树", "树"],
    "basket": ["篮子", "木篮", "菜篮", "筐"],
    "crate": ["木箱", "箱子"],
    "chest": ["宝箱", "箱子", "储物箱"],
    "bowl": ["碗", "餐碗", "木碗"],
    "pot": ["锅", "陶罐", "花盆"],
    "barrel": ["木桶", "桶"],
    "chair": ["椅子", "木椅", "家具"],
    "table": ["桌子", "木桌", "家具"],
    "bed": ["床", "木床", "家具"],
    "bench": ["长凳", "凳子", "家具"],
    "stool": ["凳子", "小凳", "家具"],
    "shelf": ["架子", "书架", "家具"],
    "lamp": ["灯", "台灯", "灯笼"],
    "lantern": ["灯笼", "提灯", "灯"],
    "torch": ["火把", "火炬"],
    "banner": ["旗帜", "挂旗", "装饰"],
    "rug": ["地毯", "装饰"],
    "sword": ["剑", "武器"],
    "axe": ["斧头", "斧子", "工具"],
    "pickaxe": ["镐子", "矿镐", "工具"],
    "hammer": ["锤子", "铁锤", "工具"],
    "hoe": ["锄头", "工具"],
    "bow": ["弓", "武器"],
    "shield": ["盾牌", "防具"],
    "helm": ["头盔", "防具"],
    "helmet": ["头盔", "防具"],
    "armor": ["护甲", "盔甲", "防具"],
    "breastplate": ["胸甲", "护甲"],
    "hair": ["头发", "发型", "角色"],
    "beard": ["胡子", "胡须", "角色"],
    "head": ["头部", "头", "角色"],
    "body": ["身体", "躯干", "角色"],
    "eyes": ["眼睛", "角色"],
    "brows": ["眉毛", "角色"],
    "rabbit": ["兔子", "动物"],
    "fox": ["狐狸", "动物"],
    "deer": ["鹿", "动物"],
    "sheep": ["绵羊", "羊", "动物"],
    "racoon": ["浣熊", "动物"],
    "raccoon": ["浣熊", "动物"],
    "duck": ["鸭子", "动物"],
    "squirrel": ["松鼠", "动物"],
    "wolf": ["狼", "动物"],
    "goblin": ["哥布林", "怪物"],
    "zombie": ["僵尸", "怪物"],
    "skeleton": ["骷髅", "怪物"],
    "stone": ["石头", "石块", "矿石"],
    "wood": ["木头", "原木", "木材"],
    "log": ["原木", "木头"],
    "ingot": ["金属锭", "锭"],
    "ore": ["矿石", "原矿"],
    "cloth": ["布料", "织物"],
    "thread": ["线", "纱线"],
    "potion": ["药水", "瓶子"],
    "seed": ["种子"],
    "seeds": ["种子"],
    "fence": ["栅栏", "围栏"],
    "door": ["门", "木门"],
    "window": ["窗户", "窗"],
    "sign": ["木牌", "招牌", "标志"],
    "anvil": ["铁砧", "工作台"],
    "workbench": ["工作台", "家具"],
    "outfit": ["服装", "衣服", "套装"],
    "hood": ["兜帽", "帽子"],
}

# Mapping from Stonehearth directory/catalog categories to compact style_refs categories
STYLE_CAT_MAP: dict[str, str] = {
    "food": "food",
    "consumables": "food",
    "plants": "plant",
    "crops": "plant",
    "trees": "plant",
    "furniture": "furniture",
    "containers": "prop",
    "decoration": "prop",
    "resources": "prop",
    "refined": "prop",
    "gizmos": "prop",
    "loot": "prop",
    "toys": "prop",
    "boulders": "prop",
    "tools": "tool",
    "weapons": "tool",
    "armor": "armor",
    "outfits": "character",
    "humans": "character",
    "npc": "character",
    "rabbit_biped": "character",
    "critters": "animal",
    "pets": "animal",
    "rabbit": "animal",
    "monsters": "animal",
    "jobs": "character",
}

STYLE_CAT_ASPECT_HINTS: dict[str, str] = {
    "food": "compact low-to-square (e.g. 12x10x12)",
    "plant": "vertical or squat organic (e.g. 16x22x16)",
    "prop": "chunky readable silhouette (e.g. 20x20x20)",
    "furniture": "sturdy blocky frame with thick legs",
    "tool": "thick readable shaft and oversized blocky head",
    "armor": "chunky modular wearable shell",
    "animal": "chubby torso, oversized blocky head, stubby legs",
    "character": "stylized chunky chibi proportions with distinct head, torso, and hair/accessory blocks",
}


def _slug(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_") or "item"


def _snap_res(max_dim: int) -> int:
    for b in RES_BUCKETS:
        if max_dim <= b:
            return b
    return 64


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _read_qb(path: Path, *, return_voxels: bool = False) -> dict[str, Any]:
    """Parse Qubicle Binary (.qb) supporting version 0x0101, multi-matrix, compressed 0/1."""
    data = path.read_bytes()
    if len(data) < 24:
        raise ValueError("QB file too short")
    version, color_fmt, z_orient, compressed, vis_mask, num_matrices = struct.unpack_from("<6I", data, 0)
    offset = 24
    matrices: list[dict[str, Any]] = []
    all_coords: list[np.ndarray] = []
    all_rgb: list[np.ndarray] = []

    next_slice_flag = 6
    code_flag = 2

    for _ in range(num_matrices):
        if offset >= len(data):
            break
        name_len = data[offset]
        offset += 1
        name = data[offset : offset + name_len].decode("utf-8", errors="replace")
        offset += name_len
        sx, sy, sz = struct.unpack_from("<3I", data, offset)
        offset += 12
        px, py, pz = struct.unpack_from("<3i", data, offset)
        offset += 12

        total = sx * sy * sz
        if total == 0:
            matrices.append({"name": name, "size": [sx, sy, sz], "pos": [px, py, pz], "filled": 0})
            continue

        arr = np.zeros((sz, sy, sx, 4), dtype=np.uint8)
        if compressed == 0:
            byte_len = total * 4
            chunk = data[offset : offset + byte_len]
            offset += byte_len
            if len(chunk) < byte_len:
                raise ValueError(f"Truncated uncompressed QB matrix '{name}'")
            arr = np.frombuffer(chunk, dtype=np.uint8).reshape((sz, sy, sx, 4))
        else:
            z = 0
            while z < sz and offset + 4 <= len(data):
                idx = 0
                while offset + 4 <= len(data):
                    val = struct.unpack_from("<I", data, offset)[0]
                    offset += 4
                    if val == next_slice_flag:
                        break
                    if val == code_flag:
                        count, color = struct.unpack_from("<2I", data, offset)
                        offset += 8
                        cb = struct.pack("<I", color)
                        for _c in range(count):
                            if idx >= sx * sy:
                                break
                            yy, xx = divmod(idx, sx)
                            arr[z, yy, xx] = (cb[0], cb[1], cb[2], cb[3])
                            idx += 1
                    else:
                        if idx < sx * sy:
                            cb = struct.pack("<I", val)
                            yy, xx = divmod(idx, sx)
                            arr[z, yy, xx] = (cb[0], cb[1], cb[2], cb[3])
                        idx += 1
                z += 1

        occ = arr[..., 3] != 0
        filled = int(np.count_nonzero(occ))
        matrices.append({"name": name, "size": [int(sx), int(sy), int(sz)], "pos": [int(px), int(py), int(pz)], "filled": filled})
        if filled > 0:
            zz, yy, xx = np.nonzero(occ)
            # World-ish coords using matrix offset (x, y, z)
            world = np.stack([xx + px, yy + py, zz + pz], axis=1)
            rgb = arr[zz, yy, xx, :3]
            if color_fmt == 1:  # BGRA
                rgb = rgb[:, ::-1]
            all_coords.append(world)
            all_rgb.append(rgb)

    if not all_coords:
        return {
            "version": f"0x{version:04x}",
            "z_axis_orientation": int(z_orient),
            "compressed": bool(compressed),
            "visibility_mask_encoded": bool(vis_mask),
            "matrix_count": len(matrices),
            "matrix_names": [m["name"] for m in matrices if m["name"]],
            "grid_xyz": [0, 0, 0],
            "bbox_xyz": [0, 0, 0],
            "aspect_ratio": [1.0, 1.0, 1.0],
            "filled_voxels": 0,
            "fill_ratio": 0.0,
            "symmetry_x": False,
            "symmetry_z": False,
            "recommended_res": 16,
            "color_count": 0,
            "palette_hex": [],
            "saturation_median": 0.0,
            "saturation_p90": 0.0,
            "value_median": 0.0,
            "value_range": [0.0, 0.0],
        }

    coords = np.concatenate(all_coords, axis=0)
    rgb = np.concatenate(all_rgb, axis=0)
    mn = coords.min(axis=0)
    mx = coords.max(axis=0)
    rel = coords - mn
    bx, by, bz = (int(mx[0] - mn[0] + 1), int(mx[1] - mn[1] + 1), int(mx[2] - mn[2] + 1))

    # Note: in Stonehearth QB, orientation=1 usually means Y-up or Z-up depending on exporter;
    # keep raw QB bbox axes [bx, by, bz] plus max axis for resolution snapping.
    filled = int(len(coords))
    bbox_vol = max(1, bx * by * bz)
    fill_ratio = round(filled / bbox_vol, 3)

    # Symmetry check on X and Z (within tight bbox)
    coord_set = {(int(x), int(y), int(z)) for x, y, z in rel}
    sym_x_hits = sum(1 for (x, y, z) in coord_set if (bx - 1 - x, y, z) in coord_set)
    sym_z_hits = sum(1 for (x, y, z) in coord_set if (x, y, bz - 1 - z) in coord_set)
    symmetry_x = (sym_x_hits / max(1, filled)) >= 0.85
    symmetry_z = (sym_z_hits / max(1, filled)) >= 0.85

    # Palette & HSV stats
    uniq_rgb = np.unique(rgb, axis=0)
    color_count = int(len(uniq_rgb))
    k_pal = max(1, min(8, color_count))
    pal_rgb = wu_palette(rgb, k=k_pal)
    pal_hex = [_rgb_to_hex(c) for c in pal_rgb]

    hsv_sample = rgb if len(rgb) <= 5000 else rgb[np.linspace(0, len(rgb) - 1, 5000, dtype=int)]
    sats = []
    vals = []
    for rr, gg, bb in hsv_sample:
        _, s, v = colorsys.rgb_to_hsv(float(rr) / 255.0, float(gg) / 255.0, float(bb) / 255.0)
        sats.append(s)
        vals.append(v)
    sats_arr = np.asarray(sats, dtype=np.float64)
    vals_arr = np.asarray(vals, dtype=np.float64)

    max_dim = max(bx, by, bz)
    min_nonzero = max(1, min(bx, by, bz))
    aspect = [round(bx / min_nonzero, 2), round(by / min_nonzero, 2), round(bz / min_nonzero, 2)]

    # Overall declared grid size (from single matrix or bbox)
    if len(matrices) == 1:
        grid_xyz = matrices[0]["size"]
    else:
        grid_xyz = [bx, by, bz]

    result = {
        "version": f"0x{version:04x}",
        "z_axis_orientation": int(z_orient),
        "compressed": bool(compressed),
        "visibility_mask_encoded": bool(vis_mask),
        "matrix_count": len(matrices),
        "matrix_names": [m["name"] for m in matrices if m["name"]][:24],
        "grid_xyz": [int(v) for v in grid_xyz],
        "bbox_xyz": [bx, by, bz],
        "aspect_ratio": aspect,
        "filled_voxels": filled,
        "fill_ratio": fill_ratio,
        "symmetry_x": bool(symmetry_x),
        "symmetry_z": bool(symmetry_z),
        "recommended_res": _snap_res(max_dim),
        "color_count": color_count,
        "palette_hex": pal_hex,
        "saturation_median": round(float(np.median(sats_arr)), 3),
        "saturation_p90": round(float(np.percentile(sats_arr, 90)), 3),
        "value_median": round(float(np.median(vals_arr)), 3),
        "value_range": [round(float(np.min(vals_arr)), 3), round(float(np.max(vals_arr)), 3)],
    }
    if return_voxels:
        result["_coords"] = rel
        result["_rgb"] = rgb
    return result


def _render_iso_preview(
    coords: np.ndarray,
    rgb: np.ndarray,
    out_path: Path,
    *,
    size: int = 384,
    bg: tuple[int, int, int, int] = (26, 30, 36, 255),
) -> None:
    """Render a crisp 2.5D isometric voxel preview PNG with 3-face directional shading."""
    if coords.size == 0:
        return
    occ = {
        (int(a), int(b), int(c)): (int(col[0]), int(col[1]), int(col[2]))
        for (a, b, c), col in zip(coords, rgb)
    }
    bx = int(coords[:, 0].max() + 1)
    bz = int(coords[:, 2].max() + 1)
    hw = max(3.0, min(28.0, (size * 0.72) / max(1.0, float(bx + bz))))
    hh = hw * 0.5
    vh = hw

    def proj(a: int, b: int, c: int) -> tuple[float, float]:
        return (a - c) * hw, (a + c) * hh - b * vh

    order = sorted(occ.keys(), key=lambda p: (p[0] + p[2], p[1], -p[0]))
    xs: list[float] = []
    ys: list[float] = []
    for a, b, c in order:
        px, py = proj(a, b, c)
        xs.extend([px - hw, px + hw])
        ys.extend([py - hh, py + vh + hh])
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y, 1.0)
    scale = (size * 0.84) / span
    ox = size / 2.0 - ((min_x + max_x) / 2.0) * scale
    oy = size / 2.0 - ((min_y + max_y) / 2.0) * scale

    im = Image.new("RGBA", (size, size), bg)
    draw = ImageDraw.Draw(im)

    def shade(col: tuple[int, int, int], f: float) -> tuple[int, int, int, int]:
        return (min(255, int(col[0] * f)), min(255, int(col[1] * f)), min(255, int(col[2] * f)), 255)

    w = hw * scale
    h = hh * scale
    v = vh * scale
    for a, b, c in order:
        col = occ[(a, b, c)]
        px, py = proj(a, b, c)
        cx = ox + px * scale
        cy = oy + py * scale
        if (a, b + 1, c) not in occ:
            draw.polygon([(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)], fill=shade(col, 1.0))
        if (a, b, c + 1) not in occ:
            draw.polygon([(cx - w, cy), (cx, cy + h), (cx, cy + h + v), (cx - w, cy + v)], fill=shade(col, 0.84))
        if (a + 1, b, c) not in occ:
            draw.polygon([(cx + w, cy), (cx, cy + h), (cx, cy + h + v), (cx + w, cy + v)], fill=shade(col, 0.70))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path)


def _load_locale(root: Path) -> dict[str, Any]:
    en_path = root / "locales" / "en.json"
    if not en_path.is_file():
        return {}
    try:
        return json.loads(en_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _resolve_i18n(val: Any, locale: dict[str, Any]) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    m = re.match(r"^i18n\((?:[^:]+:)?([^)]+)\)$", s)
    if not m:
        return s or None
    key_path = m.group(1)
    cur: Any = locale
    for part in key_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur.strip() if isinstance(cur, str) and cur.strip() else None


def _resolve_file_ref(base_dir: Path, ref: str) -> Path | None:
    s = ref.strip()
    m = re.match(r"^file\(([^)]+)\)$", s)
    if m:
        cand = (base_dir / m.group(1)).resolve()
        return cand if cand.is_file() else None
    return None


def _extract_model_refs(data: dict[str, Any], base_dir: Path) -> list[Path]:
    out: list[Path] = []
    variants = ((data.get("components") or {}).get("model_variants")) or {}
    if not isinstance(variants, dict):
        return out
    order = ["default"] + [k for k in variants.keys() if k != "default"]
    for key in order:
        block = variants.get(key)
        if not isinstance(block, dict):
            continue
        for item in block.get("models") or []:
            if isinstance(item, str):
                p = _resolve_file_ref(base_dir, item)
                if p and p.suffix.lower() == ".qb" and p not in out:
                    out.append(p)
            elif isinstance(item, dict) and isinstance(item.get("items"), list):
                for sub in item["items"]:
                    if isinstance(sub, str):
                        p = _resolve_file_ref(base_dir, sub)
                        if p and p.suffix.lower() == ".qb" and p not in out:
                            out.append(p)
    return out


def _build_keywords(
    stem: str,
    name_en: str | None,
    desc_en: str | None,
    material_tags: list[str],
    category: str,
    rel_parts: tuple[str, ...],
) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()

    def add(tok: str) -> None:
        t = tok.strip().lower()
        if not t or len(t) < 2 or t in seen:
            return
        seen.add(t)
        tokens.append(t)

    add(category)
    raw_words = re.split(r"[^a-zA-Z0-9\u4e00-\u9fff]+", " ".join(filter(None, [stem, name_en or "", " ".join(material_tags), " ".join(rel_parts)])))
    for w in raw_words:
        wl = w.lower()
        if wl in {
            "entities",
            "jobs",
            "data",
            "mixins",
            "stonehearth",
            "default",
            "common",
            "items",
            "stockpile",
            "models",
            "json",
            "png",
            "qb",
            "of",
            "the",
            "and",
            "for",
            "with",
            "in",
            "to",
            "from",
            "file",
        }:
            continue
        if wl.isdigit():
            continue
        add(wl)
        if wl in ZH_KEYWORDS:
            for zh in ZH_KEYWORDS[wl]:
                add(zh)
    if desc_en:
        for w in re.split(r"[^a-zA-Z]+", desc_en):
            wl = w.lower()
            if wl in ZH_KEYWORDS:
                add(wl)
                for zh in ZH_KEYWORDS[wl]:
                    add(zh)
    return tokens[:32]


def _infer_style_tags(geom: dict[str, Any], category: str, material_tags: list[str]) -> list[str]:
    tags: list[str] = ["low_poly_voxel"]
    bx, by, bz = geom.get("bbox_xyz") or [0, 0, 0]
    max_d = max(bx, by, bz, 1)
    if max_d <= 14:
        tags.append("mini_prop")
    elif max_d <= 24:
        tags.append("chunky_prop")
    elif max_d <= 36:
        tags.append("medium_asset")
    else:
        tags.append("large_asset")

    if geom.get("fill_ratio", 0) >= 0.55:
        tags.append("compact_solid")
    elif geom.get("fill_ratio", 0) <= 0.25:
        tags.append("airy_silhouette")

    if geom.get("symmetry_x") or geom.get("symmetry_z"):
        tags.append("symmetric")
    if geom.get("matrix_count", 1) > 1:
        tags.append("multi_part")

    sat = geom.get("saturation_median", 0.0)
    if sat <= 0.25:
        tags.append("desaturated_muted")
    elif sat <= 0.55:
        tags.append("warm_muted_palette")
    else:
        tags.append("vivid_accent_palette")

    if category in {"food", "plants", "crops"}:
        tags.append("organic_chunky")
    elif category in {"furniture", "containers"}:
        tags.append("blocky_carpentry")
    elif category in {"humans", "outfits", "armor"}:
        tags.append("character_modular")

    for mt in material_tags:
        if mt in {"wood", "stone", "cloth", "metal", "leather", "clay"} and mt not in tags:
            tags.append(mt)
    return tags[:12]


def _infer_parts_hint(geom: dict[str, Any], name_en: str | None, category: str) -> list[str]:
    mnames = [m for m in (geom.get("matrix_names") or []) if m and m.lower() not in {"default", "matrix", "layer0"}]
    if mnames:
        return [f"{m.replace('_', ' ')} block" for m in mnames[:6]]
    if category == "food":
        return ["compact chunky food mass", "muted natural color bands"]
    if category in {"plants", "crops"}:
        return ["chunky organic stem/base", "clustered blocky foliage"]
    if category == "furniture":
        return ["sturdy blocky wooden frame", "thick readable supports"]
    if category in {"humans", "character"}:
        return ["blocky stylized head/body part", "clean hard-edged color blocks"]
    label = (name_en or category).lower()
    return [f"chunky {label} body", "flat local color regions"]


def _is_building_or_huge(rel_str: str, geom: dict[str, Any], domain: str, category: str) -> bool:
    if domain == "entities" and category in {"terrain", "construction", "landmark", "nav_grid", "gizmos", "presence", "test"}:
        return True
    low = rel_str.lower()
    if any(k in low for k in BUILDING_KEYWORDS):
        return True
    bx, by, bz = geom.get("bbox_xyz") or [0, 0, 0]
    return max(bx, by, bz) > 48


def _safe_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists() or src.stat().st_size != dst.stat().st_size:
        shutil.copy2(src, dst)


def _discover_candidates(root: Path) -> list[dict[str, Any]]:
    """Collect candidate cases across entities/, jobs/, data/, and mixins/."""
    locale = _load_locale(root)
    candidates: list[dict[str, Any]] = []
    claimed_qbs: set[Path] = set()

    # 1) Entity-JSON-driven discovery across entities/, jobs/, data/, mixins/
    for domain in ("entities", "jobs", "data", "mixins"):
        dpath = root / domain
        if not dpath.is_dir():
            continue
        for jpath in sorted(dpath.rglob("*.json")):
            if any(tok in jpath.stem.lower() for tok in SKIP_FILENAME_TOKENS):
                continue
            try:
                data = json.loads(jpath.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("type") != "entity":
                continue

            rel = jpath.relative_to(root)
            rel_parts = rel.parts
            if domain == "entities":
                category = rel_parts[1] if len(rel_parts) > 2 else "misc"
            elif domain == "jobs":
                category = f"job_{rel_parts[1]}" if len(rel_parts) > 2 else "jobs"
            elif domain == "data":
                category = rel_parts[1] if len(rel_parts) > 2 else "data_misc"
            else:
                category = "mixins"

            ed = data.get("entity_data") or {}
            cat_info = ed.get("stonehearth:catalog") or {}
            name_en = _resolve_i18n(cat_info.get("display_name"), locale)
            desc_en = _resolve_i18n(cat_info.get("description"), locale)
            raw_tags = cat_info.get("material_tags") or []
            if isinstance(raw_tags, str):
                material_tags = [t.strip() for t in raw_tags.split() if t.strip()]
            elif isinstance(raw_tags, list):
                material_tags = [str(t).strip() for t in raw_tags if isinstance(t, str) and t.strip()]
            else:
                material_tags = []

            # Icon resolution
            icon_path: Path | None = None
            if isinstance(cat_info.get("icon"), str):
                icon_path = _resolve_file_ref(jpath.parent, cat_info["icon"])
            if icon_path is None:
                same_png = jpath.with_suffix(".png")
                if same_png.is_file():
                    icon_path = same_png
            if icon_path is None:
                dir_pngs = sorted(p for p in jpath.parent.iterdir() if p.is_file() and p.suffix.lower() == ".png")
                if len(dir_pngs) == 1:
                    icon_path = dir_pngs[0]

            # Model resolution (main + variants)
            model_refs = _extract_model_refs(data, jpath.parent)
            dir_qbs = sorted(p for p in jpath.parent.iterdir() if p.is_file() and p.suffix.lower() == ".qb")
            if not model_refs:
                same_qb = jpath.with_suffix(".qb")
                if same_qb.is_file():
                    model_refs = [same_qb]
                elif dir_qbs:
                    model_refs = [dir_qbs[0]]
            if not model_refs:
                continue

            main_qb = model_refs[0]
            variants = [p for p in dir_qbs if p != main_qb]
            for extra in model_refs[1:]:
                if extra not in variants:
                    variants.append(extra)

            # Avoid duplicate claims when iconic/variants share same folder
            # Note: keep entities/humans/*.qb unclaimed so hair/beard/head/body parts are also indexed individually
            if not (domain == "entities" and category == "humans"):
                claimed_qbs.add(main_qb.resolve())
                for v in variants:
                    claimed_qbs.add(v.resolve())

            case_slug = _slug("_".join(rel_parts[2:-1] + (jpath.stem,))) if len(rel_parts) > 3 else _slug(jpath.stem)
            if domain == "entities" and category == "food" and len(rel_parts) > 3:
                case_slug = _slug(jpath.stem)

            candidates.append(
                {
                    "domain": domain,
                    "category": category,
                    "case_id": case_slug[:64],
                    "stem": jpath.stem,
                    "rel_parts": rel_parts,
                    "entity_json": jpath,
                    "model_qb": main_qb,
                    "icon_png": icon_path,
                    "variants": variants,
                    "name_en": name_en,
                    "desc_en": desc_en,
                    "catalog_category": cat_info.get("category"),
                    "material_tags": material_tags,
                    "is_item": bool(cat_info.get("is_item", False)),
                }
            )

    # 2) Standalone .qb parts (e.g. entities/humans/female/hair_1.qb, beard.qb, data/models/*.qb, jobs/*)
    for domain in ("entities", "jobs", "data", "mixins"):
        dpath = root / domain
        if not dpath.is_dir():
            continue
        for qb in sorted(dpath.rglob("*.qb")):
            if qb.resolve() in claimed_qbs:
                continue
            rel = qb.relative_to(root)
            rel_parts = rel.parts
            stem_low = qb.stem.lower()
            if domain == "entities":
                base_cat = rel_parts[1] if len(rel_parts) > 2 else "misc"
                if base_cat == "humans":
                    if "hair" in stem_low or "beard" in stem_low or "brows" in stem_low or "chops" in stem_low:
                        category = "humans_hair"
                    else:
                        category = "humans_body"
                else:
                    category = base_cat
            elif domain == "jobs":
                category = f"job_{rel_parts[1]}" if len(rel_parts) > 2 else "jobs"
            elif domain == "data":
                category = rel_parts[1] if len(rel_parts) > 2 else "data_misc"
            else:
                category = "mixins"

            same_png = qb.with_suffix(".png")
            icon_path = same_png if same_png.is_file() else None
            # Build readable name from path
            if len(rel_parts) >= 3:
                case_slug = _slug("_".join(rel_parts[2:-1] + (qb.stem,)))
            else:
                case_slug = _slug(qb.stem)
            readable = qb.stem.replace("_", " ").title()
            if domain == "entities" and category in {"humans_hair", "humans_body"} and len(rel_parts) >= 4:
                gender = rel_parts[2].title()
                readable = f"{gender} {readable}"

            candidates.append(
                {
                    "domain": domain,
                    "category": category,
                    "case_id": case_slug[:64],
                    "stem": qb.stem,
                    "rel_parts": rel_parts,
                    "entity_json": None,
                    "model_qb": qb,
                    "icon_png": icon_path,
                    "variants": [],
                    "name_en": readable,
                    "desc_en": None,
                    "catalog_category": category,
                    "material_tags": [category],
                    "is_item": False,
                }
            )
            claimed_qbs.add(qb.resolve())

    # Deduplicate case_id within same (domain, category)
    used_ids: Counter[tuple[str, str, str]] = Counter()
    for c in candidates:
        key = (c["domain"], c["category"], c["case_id"])
        idx = used_ids[key]
        used_ids[key] += 1
        if idx > 0:
            c["case_id"] = f"{c['case_id']}_{idx + 1}"
    return candidates


def _export_style_refs(records: list[dict[str, Any]], out_path: Path) -> dict[str, Any]:
    """Aggregate sanitized statistical style guide (NO paths, NO filenames, NO official names)."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_sats: list[float] = []
    all_vals_lo: list[float] = []
    all_vals_hi: list[float] = []
    all_cc: list[int] = []

    for rec in records:
        geom = rec["geometry"]
        style = rec["style"]
        domain = rec["domain"]
        cat = rec["category"]
        if geom.get("filled_voxels", 0) <= 0:
            continue
        if _is_building_or_huge(rec["source"]["model_qb"], geom, domain, cat):
            continue
        sc = STYLE_CAT_MAP.get(cat, "character" if cat.startswith(("job_", "humans_")) else "prop")
        grouped[sc].append(rec)
        all_sats.append(style["saturation_median"])
        all_vals_lo.append(style["value_range"][0])
        all_vals_hi.append(style["value_range"][1])
        all_cc.append(style["color_count"])

    categories_out: dict[str, Any] = {}
    archetypes_out: list[dict[str, Any]] = []

    for sc, items in sorted(grouped.items()):
        max_dims = [max(it["geometry"]["bbox_xyz"]) for it in items]
        med_res = _snap_res(int(round(float(np.median(max_dims)))))
        ccs = [it["style"]["color_count"] for it in items]
        cc_lo = max(3, int(np.percentile(ccs, 15)))
        cc_hi = max(cc_lo + 1, min(12, int(np.percentile(ccs, 85))))

        # Aggregate signature palette by clustering representative colors of this category
        rgb_pool: list[list[int]] = []
        for it in items:
            for hx in it["style"]["palette_hex"]:
                s = hx.lstrip("#")
                if len(s) == 6:
                    rgb_pool.append([int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)])
        sig_hex: list[str] = []
        if rgb_pool:
            sig_hex = [_rgb_to_hex(c) for c in wu_palette(np.asarray(rgb_pool, dtype=np.uint8), k=6)]

        categories_out[sc] = {
            "count": len(items),
            "recommended_res": med_res,
            "aspect_hint": STYLE_CAT_ASPECT_HINTS.get(sc, "chunky readable silhouette"),
            "typical_colors": [cc_lo, cc_hi],
            "signature_palette": sig_hex,
        }

        # Pick up to 12 diverse archetypes (prioritize items with icons + richer tags)
        scored = sorted(
            items,
            key=lambda it: (
                1 if it["has_icon"] else 0,
                len(it["semantics"].get("keywords") or []),
                it["style"]["color_count"],
            ),
            reverse=True,
        )
        picked: list[dict[str, Any]] = []
        seen_sigs: set[tuple[int, int]] = set()
        for it in scored:
            bx, by, bz = it["geometry"]["bbox_xyz"]
            sig = (_snap_res(max(bx, by, bz)), it["style"]["color_count"] // 2)
            if len(picked) < 12 and (sig not in seen_sigs or len(picked) < 6):
                seen_sigs.add(sig)
                picked.append(it)
            if len(picked) >= 12:
                break

        for idx, it in enumerate(picked, start=1):
            # Sanitize: strip any game/file identifiers from archetype tags and mass patterns
            clean_tags = [
                t
                for t in (it["semantics"].get("keywords") or [])
                if "stonehearth" not in t and ".qb" not in t and ".png" not in t and len(t) <= 20
            ][:14]
            archetypes_out.append(
                {
                    "id": f"arch_{sc}_{idx:02d}",
                    "category": sc,
                    "tags": clean_tags,
                    "size_xyz": it["geometry"]["bbox_xyz"],
                    "recommended_res": it["geometry"]["recommended_res"],
                    "color_count": min(12, it["style"]["color_count"]),
                    "palette_hex": it["style"]["palette_hex"][:6],
                    "mass_pattern": it["semantics"].get("parts") or [],
                }
            )

    sat_lo = round(float(np.percentile(all_sats, 10)), 2) if all_sats else 0.18
    sat_hi = round(float(np.percentile(all_sats, 90)), 2) if all_sats else 0.68
    val_lo = round(float(np.percentile(all_vals_lo, 15)), 2) if all_vals_lo else 0.22
    val_hi = round(float(np.percentile(all_vals_hi, 85)), 2) if all_vals_hi else 0.88
    tc_lo = max(3, int(np.percentile(all_cc, 15))) if all_cc else 4
    tc_hi = min(12, int(np.percentile(all_cc, 85))) if all_cc else 9

    payload = {
        "schema": SCHEMA_STYLE_REFS,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "palette_guidelines": {
            "saturation_range": [sat_lo, sat_hi],
            "value_range": [val_lo, val_hi],
            "typical_colors": [tc_lo, tc_hi],
            "style_notes": (
                "Low-to-medium saturation earthy woods, muted foliage greens, "
                "warm ochre/terracotta accents, chunky flat color blocks, minimal pure black/white."
            ),
        },
        "categories": categories_out,
        "archetypes": archetypes_out,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _write_readme(out_dir: Path, stats: dict[str, Any]) -> None:
    lines = [
        "# HearthVox 本地多模态案例库（Case Library）",
        "",
        "> 此目录包含从本地参考资产复制并分级整理的 `.qb` / `.png` 文件，已加入 `.gitignore`，**不会提交到 Git**。",
        "",
        "## 目录结构",
        "",
        "```text",
        "case_library/",
        "├── index.jsonl                  # 全量案例总索引（每行一条 JSON）",
        "├── stats.json                   # 按域/品类/配对状态统计",
        "├── README.md                    # 本说明文件",
        "└── cases/",
        "    └── <domain>/                # entities / jobs / data / mixins",
        "        └── <category>/          # food / plants / furniture / humans_hair / job_* / ...",
        "            └── <case_id>/       # 单个案例独立文件夹",
        "                ├── meta.json    # 几何特征、色板、风格标签、语义描述、别名、源路径",
        "                ├── model.qb     # 主体素模型（全库已按 SHA-256 去重）",
        "                ├── icon.png     # 原始参考图片（如有）",
        "                ├── preview.png  # 缺失图标或共用图标时自动渲染的等距真实预览图",
        "                └── variants/    # 变体模型（如有，如 rotting / empty / female 等）",
        "```",
        "",
        "## 当前统计",
        "",
        f"- 原始扫描候选：**{stats.get('raw_candidates', stats['total_cases'])}**",
        f"- 去重清洗后案例数：**{stats['total_cases']}**（合并重复模型 **{stats.get('dedup_merged', 0)}** 条）",
        f"- 含原始图标：**{stats['paired_cases']}**（其中共用图标已补真实预览图：**{stats.get('shared_icon_cases', 0)}**）",
        f"- 自动渲染 `preview.png`：**{stats.get('rendered_previews', 0)}**",
        f"- 含变体模型：**{stats['cases_with_variants']}**",
        f"- 解析失败跳过：**{stats['skipped_errors']}**",
        "",
        "## 语义增强",
        "",
        "运行任意 OpenAI 兼容 VLM 为案例补全中文/英文语义描述、部件拆解与关键词：",
        "",
        "```bash",
        "python scripts/enrich_case_semantics.py --dry-run --limit 10",
        "python scripts/enrich_case_semantics.py --category food,plants --limit 30 --refresh-style-refs",
        "```",
        "",
    ]
    (out_dir / "README.md").write_text("\n".join(lines), encoding="utf-8")


def _is_noise_case(c: dict[str, Any], geom: dict[str, Any]) -> str | None:
    if c["category"] in SKIP_CATEGORIES:
        return "skip_category"
    rel_src = str(c["model_qb"]).lower().replace("\\", "/")
    for tok in NOISE_PATH_TOKENS:
        if tok in rel_src:
            return f"noise_token:{tok}"
    bx, by, bz = geom.get("bbox_xyz") or [0, 0, 0]
    if geom.get("filled_voxels", 0) < 8 or max(bx, by, bz) <= 2:
        return "tiny_scaled_proxy"
    return None


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _case_rank(item: dict[str, Any]) -> tuple[int, int, int, int, int]:
    c = item["cand"]
    return (
        1 if c["domain"] == "entities" else 0,
        1 if c["entity_json"] is not None else 0,
        1 if c["icon_png"] is not None else 0,
        1 if (c["name_en"] and c["desc_en"]) else 0,
        len(c["variants"]),
    )


def build_library(
    *,
    input_root: Path,
    output_dir: Path,
    style_refs_out: Path | None,
    paired_only: bool = False,
    limit: int = 0,
    no_copy: bool = False,
    clean: bool = True,
    render_previews: bool = True,
    render_all_previews: bool = False,
) -> dict[str, Any]:
    candidates = _discover_candidates(input_root)
    if paired_only:
        candidates = [c for c in candidates if c["icon_png"] is not None]
    if limit > 0:
        candidates = candidates[:limit]

    cases_root = output_dir / "cases"
    if not no_copy and cases_root.exists():
        shutil.rmtree(cases_root)
    output_dir.mkdir(parents=True, exist_ok=True)
    cases_root.mkdir(parents=True, exist_ok=True)

    # Pass 1: parse QB, optionally filter noise, and deduplicate by model.qb SHA-256
    parsed_items: list[dict[str, Any]] = []
    skipped_errors = 0
    skipped_noise: Counter[str] = Counter()
    dedup_merged = 0
    by_qb_hash: dict[str, dict[str, Any]] = {}

    for idx, c in enumerate(candidates, start=1):
        try:
            geom = _read_qb(c["model_qb"], return_voxels=False)
        except Exception:
            skipped_errors += 1
            continue

        if clean:
            reason = _is_noise_case(c, geom)
            if reason:
                skipped_noise[reason] += 1
                continue

        qb_sha = _file_sha256(c["model_qb"])
        icon_sha = _file_sha256(c["icon_png"]) if c["icon_png"] else None
        item = {"cand": c, "geom": geom, "qb_sha": qb_sha, "icon_sha": icon_sha, "aliases": []}

        if clean:
            existing = by_qb_hash.get(qb_sha)
            if existing is None:
                by_qb_hash[qb_sha] = item
                parsed_items.append(item)
            else:
                dedup_merged += 1
                if _case_rank(item) > _case_rank(existing):
                    # Promote new item as canonical, move old into aliases
                    old_alias = f"{existing['cand']['domain']}:{existing['cand']['category']}:{existing['cand']['case_id']}"
                    item["aliases"] = existing["aliases"] + [old_alias]
                    pos = parsed_items.index(existing)
                    parsed_items[pos] = item
                    by_qb_hash[qb_sha] = item
                else:
                    new_alias = f"{c['domain']}:{c['category']}:{c['case_id']}"
                    existing["aliases"].append(new_alias)
        else:
            parsed_items.append(item)

        if idx % 250 == 0:
            print(f"[build_case_library] scanned {idx}/{len(candidates)}...")

    # Count shared icons AFTER dedup so we know which independent models share one icon.png
    icon_counts: Counter[str] = Counter(it["icon_sha"] for it in parsed_items if it["icon_sha"])

    records: list[dict[str, Any]] = []
    by_domain: Counter[str] = Counter()
    by_category: Counter[str] = Counter()
    paired_cases = 0
    shared_icon_cases = 0
    rendered_previews = 0
    cases_with_variants = 0

    for idx, it in enumerate(parsed_items, start=1):
        c = it["cand"]
        geom = it["geom"]
        icon_sha = it["icon_sha"]
        is_shared_icon = bool(icon_sha and icon_counts[icon_sha] > 1)
        need_preview = render_previews and (render_all_previews or (c["icon_png"] is None) or is_shared_icon)

        domain = c["domain"]
        category = c["category"]
        case_id = c["case_id"]
        rel_case_dir = Path("cases") / domain / category / case_id
        case_dir = output_dir / rel_case_dir

        model_rel_src = str(c["model_qb"].relative_to(input_root)).replace("\\", "/")
        icon_rel_src = str(c["icon_png"].relative_to(input_root)).replace("\\", "/") if c["icon_png"] else None
        entity_rel_src = str(c["entity_json"].relative_to(input_root)).replace("\\", "/") if c["entity_json"] else None
        variant_rel_srcs = [str(v.relative_to(input_root)).replace("\\", "/") for v in c["variants"]]

        local_model = str((rel_case_dir / "model.qb").as_posix())
        local_icon = str((rel_case_dir / "icon.png").as_posix()) if c["icon_png"] else None
        local_preview: str | None = str((rel_case_dir / "preview.png").as_posix()) if need_preview else None
        local_variants: list[str] = []

        if not no_copy:
            _safe_copy(c["model_qb"], case_dir / "model.qb")
            if c["icon_png"]:
                _safe_copy(c["icon_png"], case_dir / "icon.png")
            for vp in c["variants"]:
                vdst = case_dir / "variants" / vp.name
                _safe_copy(vp, vdst)
                local_variants.append(str((rel_case_dir / "variants" / vp.name).as_posix()))
            if need_preview:
                try:
                    vox = _read_qb(c["model_qb"], return_voxels=True)
                    _render_iso_preview(vox["_coords"], vox["_rgb"], case_dir / "preview.png")
                    rendered_previews += 1
                except Exception:
                    local_preview = None
        else:
            local_variants = [str((rel_case_dir / "variants" / vp.name).as_posix()) for vp in c["variants"]]

        keywords = _build_keywords(
            c["stem"],
            c["name_en"],
            c["desc_en"],
            c["material_tags"],
            category,
            c["rel_parts"],
        )
        style_tags = _infer_style_tags(geom, category, c["material_tags"])
        parts_hint = _infer_parts_hint(geom, c["name_en"], category)

        meta: dict[str, Any] = {
            "schema": SCHEMA_CASE,
            "id": f"{domain}:{category}:{case_id}",
            "case_id": case_id,
            "domain": domain,
            "category": category,
            "catalog_category": c["catalog_category"],
            "is_item": c["is_item"],
            "has_model": True,
            "has_icon": bool(c["icon_png"]),
            "has_preview": bool(local_preview),
            "shared_icon": is_shared_icon,
            "has_variants": bool(c["variants"]),
            "aliases": it["aliases"],
            "model_sha256": it["qb_sha"][:16],
            "files": {
                "dir": rel_case_dir.as_posix(),
                "model_qb": local_model,
                "icon_png": local_icon,
                "preview_png": local_preview,
                "variants": local_variants,
            },
            "source": {
                "entity_json": entity_rel_src,
                "model_qb": model_rel_src,
                "icon_png": icon_rel_src,
                "variants": variant_rel_srcs,
            },
            "geometry": {
                "version": geom["version"],
                "matrix_count": geom["matrix_count"],
                "matrix_names": geom["matrix_names"],
                "grid_xyz": geom["grid_xyz"],
                "bbox_xyz": geom["bbox_xyz"],
                "aspect_ratio": geom["aspect_ratio"],
                "filled_voxels": geom["filled_voxels"],
                "fill_ratio": geom["fill_ratio"],
                "symmetry_x": geom["symmetry_x"],
                "symmetry_z": geom["symmetry_z"],
                "recommended_res": geom["recommended_res"],
            },
            "style": {
                "color_count": geom["color_count"],
                "palette_hex": geom["palette_hex"],
                "saturation_median": geom["saturation_median"],
                "saturation_p90": geom["saturation_p90"],
                "value_median": geom["value_median"],
                "value_range": geom["value_range"],
                "style_tags": style_tags,
            },
            "semantics": {
                "name_en": c["name_en"],
                "desc_en": c["desc_en"],
                "material_tags": c["material_tags"],
                "summary_zh": None,
                "summary_en": None,
                "parts": parts_hint,
                "keywords": keywords,
                "semantic_source": "metadata_only",
            },
        }

        if not no_copy:
            (case_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        records.append(meta)
        by_domain[domain] += 1
        by_category[f"{domain}/{category}"] += 1
        if meta["has_icon"]:
            paired_cases += 1
        if is_shared_icon:
            shared_icon_cases += 1
        if meta["has_variants"]:
            cases_with_variants += 1

        if idx % 200 == 0:
            print(f"[build_case_library] wrote {idx}/{len(parsed_items)}...")

    index_path = output_dir / "index.jsonl"
    with index_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    stats = {
        "schema": "svox.case_library_stats.v1",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input_root_name": input_root.name,
        "raw_candidates": len(candidates),
        "total_cases": len(records),
        "dedup_merged": dedup_merged,
        "skipped_noise": dict(skipped_noise.most_common()),
        "paired_cases": paired_cases,
        "shared_icon_cases": shared_icon_cases,
        "rendered_previews": rendered_previews,
        "cases_with_variants": cases_with_variants,
        "skipped_errors": skipped_errors,
        "by_domain": dict(by_domain.most_common()),
        "by_category": dict(by_category.most_common()),
    }
    (output_dir / "stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_readme(output_dir, stats)

    if style_refs_out is not None:
        style_payload = _export_style_refs(records, style_refs_out)
        stats["style_refs_categories"] = len(style_payload["categories"])
        stats["style_refs_archetypes"] = len(style_payload["archetypes"])
        stats["style_refs_bytes"] = style_refs_out.stat().st_size

    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Build tiered multimodal Case Library and sanitized style_refs JSON.")
    parser.add_argument("--input", required=True, type=Path, help="Path to Stonehearth reference folder")
    parser.add_argument("--output", default=Path("case_library"), type=Path, help="Output Case Library directory (gitignored)")
    parser.add_argument("--style-refs", default=Path("configs/style_refs.v1.json"), type=Path, help="Sanitized style_refs output path")
    parser.add_argument("--paired-only", action="store_true", help="Include only cases that have both .qb and .png")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of cases (0 = all)")
    parser.add_argument("--no-copy", action="store_true", help="Only build index/stats/style_refs without copying binaries")
    parser.add_argument("--no-clean", action="store_true", help="Disable SHA-256 dedup and noise filtering")
    parser.add_argument("--no-previews", action="store_true", help="Do not render iso preview.png for missing/shared icons")
    parser.add_argument("--render-all-previews", action="store_true", help="Render preview.png for every case")
    args = parser.parse_args()

    if not args.input.is_dir():
        print(f"Input directory not found: {args.input}", file=sys.stderr)
        return 1

    stats = build_library(
        input_root=args.input.resolve(),
        output_dir=args.output,
        style_refs_out=args.style_refs,
        paired_only=args.paired_only,
        limit=args.limit,
        no_copy=args.no_copy,
        clean=not args.no_clean,
        render_previews=not args.no_previews,
        render_all_previews=args.render_all_previews,
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
