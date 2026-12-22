"""Painter prompt skeleton. Only brace slots may be filled."""

from __future__ import annotations

from typing import Any

POSITIVE = """A single {subject} as an ultra-low-resolution chunky voxel game prop for a cozy voxel village.
Three-quarter isometric view, yaw 40 degrees, pitch 15 degrees, centered isolated object occupying about half the canvas.
Major volumes only: {masses_sentence}.
Built from very few large axis-aligned blocky cubes (roughly 10 to 16 big voxels wide across the whole object).
Strict right-angle voxel steps only, flat matte local colors, crisp hard edges between color blocks, at most 2 shade tones per material.
Keep shapes extremely simplified and chunky: big blocky silhouettes, thick sturdy handles, no tiny dots or seeds, no fine weaves, no diagonal bevels, no smooth curves.
Palette, use these and no others: {hex_list}.
Background: seamless full-bleed flat solid magenta #FF00FF extending all the way to all four image edges, no white border, no frame, no floor, no ground block, no pedestal, no reflection, no cast shadow, no scenery."""

NEGATIVE = """photorealistic, photograph, octane render, subsurface scattering, pores, filigree,
high-resolution voxel, micro-voxels, lego details, tiny dots, seeds, fine texture,
bevels, chamfered edges, slanted diagonal walls, smooth curves, clay, glossy, plastic,
thin fragile handle, tall slender arch, particles, thin wires, hair strands, dirt specks, water drops,
text, watermark, logo, multiple objects, hands, people, scenery, table, grass, room, isometric town,
building, house, cutaway, blueprint, orthographic model sheet, sprite sheet,
official game screenshot, reflection, mirror reflection, water reflection,
pedestal, base, plinth, grass block, dirt block, floating island, ground tile, cast shadow,
white border, frame, picture frame, margin, sticker outline, border line"""

VIEWPOINT = {"name": "three_quarter", "yaw_deg": 40, "pitch_deg": 15}

CATEGORY_DEFAULTS: dict[str, dict[str, Any]] = {
    "plant": {
        "subject": "carrot with leafy top",
        "assumption": "整根，带叶，不是切片",
        "masses": [
            {"name": "root", "shape": "tapered cone", "colors": ["#E07A2F", "#C45C1A"]},
            {"name": "leaves", "shape": "three chunky fronds", "colors": ["#3E7A3A", "#2F5A28"]},
        ],
        "palette": [(224, 122, 47), (196, 92, 26), (62, 122, 58), (47, 90, 40)],
    },
    "item": {
        "subject": "handheld food bowl",
        "assumption": "一件完整的食物，不是建筑",
        "masses": [
            {"name": "bowl", "shape": "chunky hemisphere", "colors": ["#6A675E", "#58564E"]},
            {"name": "stew", "shape": "flat fill", "colors": ["#3A6C31", "#371C05"]},
        ],
        "palette": [(106, 103, 94), (88, 86, 78), (58, 108, 49), (55, 28, 5)],
    },
    "prop": {
        "subject": "wooden crate",
        "assumption": "独立木箱，不是房屋",
        "masses": [
            {"name": "box", "shape": "chunky cube", "colors": ["#8B5A2B", "#654321"]},
            {"name": "bands", "shape": "flat straps", "colors": ["#46464B"]},
        ],
        "palette": [(139, 90, 43), (101, 67, 33), (70, 70, 75)],
    },
    "animal": {
        "subject": "standing animal",
        "assumption": "站立、无鞍、无骑手",
        "masses": [
            {"name": "body", "shape": "chunky torso", "colors": ["#C4A574", "#8B6914"]},
            {"name": "head", "shape": "rounded block", "colors": ["#C4A574"]},
        ],
        "palette": [(196, 165, 116), (139, 105, 20), (40, 40, 40)],
    },
    "unknown": {
        "subject": "standalone prop",
        "assumption": "一件完整独立物体",
        "masses": [
            {"name": "body", "shape": "chunky mass", "colors": ["#C8A070", "#7A5A38"]},
        ],
        "palette": [(200, 160, 112), (122, 90, 56), (60, 60, 64)],
    },
}


def masses_sentence(masses: list[dict[str, Any]]) -> str:
    parts = []
    for m in masses:
        parts.append(f"{m.get('shape') or m.get('name')}".strip())
    return "; ".join(p for p in parts if p) or "one chunky body"


def hex_list(palette: list[tuple[int, int, int]]) -> str:
    return ", ".join(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in palette)


def fill_prompt(subject: str, masses: list[dict[str, Any]], palette: list[tuple[int, int, int]]) -> str:
    return POSITIVE.format(
        subject=subject.strip() or "object",
        masses_sentence=masses_sentence(masses),
        hex_list=hex_list(palette) or "#C8A070, #3E7A3A",
    )


def painter_prompt(positive: str, negative: str) -> str:
    extra = " ".join(line.strip() for line in (negative or NEGATIVE).splitlines() if line.strip())
    return f"{positive.strip()}\nAvoid: {extra}"


def guess_category(prompt: str, hint: str | None = None) -> str:
    if hint in CATEGORY_DEFAULTS:
        return hint
    blob = (prompt or "").lower()
    if any(k in blob or k in (prompt or "") for k in ("胡萝卜", "carrot", "植物", "叶子")):
        return "plant"
    if any(k in blob for k in ("动物", "animal", "兔", "猫")):
        return "animal"
    if any(k in blob for k in ("碗", "锅", "stew", "食物")):
        return "item"
    if any(k in blob for k in ("箱", "crate", "篮", "basket")):
        return "prop"
    return hint if hint in CATEGORY_DEFAULTS else "unknown"
