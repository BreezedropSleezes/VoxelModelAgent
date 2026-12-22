"""Build and Gate-B-verify a 1024x1024 3/4 isometric LoRA training dataset from `case_library/`.

Outputs (all under gitignored `out/lora-dataset/`):
  - `out/lora-dataset/train/0001.png` .. `0064.png` (1024x1024 solid #FF00FF bg)
  - `out/lora-dataset/train/0001.txt` .. `0064.txt` (concise <=60-word SDXL-safe caption)
  - `out/lora-dataset/manifest.json`                (selection + Gate B audit metrics)
  - `out/lora-dataset/preview_grid.png`             (visual contact sheet of all accepted samples)

Usage:
    python scripts/render_lora_dataset.py --target 64 --out out/lora-dataset
"""

from __future__ import annotations

import argparse
import colorsys
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SCRIPTS_DIR = Path(__file__).resolve().parent
for p in (SRC_DIR, SCRIPTS_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from build_case_library import _read_qb  # noqa: E402
from svox.concept.gate import score_candidate  # noqa: E402
from svox.concept.paint import MAGENTA, key_magenta  # noqa: E402

TRIGGER_WORD = "svox_prop"
CAPTION_SUFFIX = (
    "as one game-prop concept for a stylized voxel village, "
    "three-quarter view, chunky readable voxel volumes, flat local color, "
    "hard edges between color regions, flat solid magenta #FF00FF background, "
    "no shadow, no pedestal, no border"
)

# Balanced category buckets totaling 64 samples by default
BUCKET_QUOTAS: list[tuple[str, int]] = [
    ("plants_crops", 16),
    ("food", 14),
    ("containers", 12),
    ("furniture", 12),
    ("tools_weapons", 6),
    ("critters_pets", 4),
]

EXCLUDED_CATEGORIES = frozenset(
    {
        "construction",
        "build",
        "landmark",
        "trees",
        "humans_hair",
        "humans_body",
        "monsters",
        "corruption",
        "npc",
        "armor",
        "models",
        "decoration",
    }
)

BAD_ID_TOKENS = (
    "_ghost",
    "_iconic",
    "cheat",
    "debug",
    "placeholder",
    "prototype",
    "wall",
    "roof",
    "floor",
    "door",
    "window",
    "fence",
    "gate",
    "bridge",
    "road",
    "stairs",
    "pillar",
    "column",
    "banner",
    "rug",
    "carpet",
    "mat_",
    "sign_",
    "talisman",
    "stem",
    "sprout",
    "bud",
    "seed",
    "rotten",
    "empty",
    "half",
    "slice",
    "serving",
    "arrow",
    "bolt",
    "bullet",
    "egg",
    "poyo",
    "dragon",
    "jacko",
    "doodles",
    "ant",
    "koda",
    "spirit",
    "zombie",
    "goblin",
)

# Strip any game-specific proper nouns from captions (copyright hygiene)
PROPER_NOUN_RE = re.compile(
    r"\b(stonehearth|amberstone|rayya'?s?|ascendancy|northern\s+alliance|hearthling|poyo|talisman|goblin|ogo|varanus|coyote\s+chief|koda|rc|na)\b",
    re.I,
)


def _bucket_of(row: dict[str, Any]) -> str | None:
    cat = str(row.get("category") or "").lower()
    ccat = str(row.get("catalog_category") or "").lower()
    if cat in EXCLUDED_CATEGORIES:
        return None
    if cat in {"plants", "crops"}:
        return "plants_crops"
    if cat == "food":
        return "food"
    if cat == "containers":
        return "containers"
    if cat == "furniture":
        return "furniture"
    if ccat == "tools" or cat == "weapons":
        return "tools_weapons"
    if cat in {"critters", "pets"}:
        return "critters_pets"
    return None


def _is_magenta_rgb(r: int, g: int, b: int) -> bool:
    return r >= 145 and b >= 135 and (r - g) >= 32 and (b - g) >= 32


def _has_magenta_risk(row: dict[str, Any], rgb: np.ndarray | None = None) -> bool:
    style = row.get("style") or {}
    for hx in (style.get("palette_hex") or [])[:6]:
        if isinstance(hx, str) and len(hx) == 7 and hx.startswith("#"):
            r, g, b = int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)
            if _is_magenta_rgb(r, g, b):
                return True
    if rgb is not None and rgb.size > 0:
        r = rgb[:, 0].astype(np.int16)
        g = rgb[:, 1].astype(np.int16)
        b = rgb[:, 2].astype(np.int16)
        hit = (r >= 145) & (b >= 135) & ((r - g) >= 32) & ((b - g) >= 32)
        if float(np.mean(hit)) > 0.03:
            return True
    return False


def _geometry_ok(row: dict[str, Any]) -> bool:
    geom = row.get("geometry") or {}
    filled = int(geom.get("filled_voxels") or 0)
    bbox = geom.get("bbox_xyz") or [0, 0, 0]
    if filled < 90 or filled > 20000:
        return False
    if len(bbox) != 3 or min(bbox) < 3 or max(bbox) > 48:
        return False
    aspect = max(bbox) / max(1, min(bbox))
    if aspect > 5.0:
        return False
    return True


def _clean_description(row: dict[str, Any]) -> str | None:
    sem = row.get("semantics") or {}
    summary = str(sem.get("summary_en") or "").strip()
    if summary:
        # Take first sentence and trim to a concise <=18 word visual phrase
        first = re.split(r"[.!?]", summary, maxsplit=1)[0].strip()
        first = PROPER_NOUN_RE.sub("", first)
        first = re.sub(r"\bvoxel\b", "", first, flags=re.I)
        first = re.sub(r"^(a|an|the)\s+", "", first, flags=re.I)
        first = re.sub(r"\s+", " ", first).strip(" ,;:-")
        words = first.split()
        if len(words) > 16:
            # Prefer cutting cleanly at the first comma or clause boundary
            parts = [p.strip() for p in first.split(",") if p.strip()]
            if parts and 5 <= len(parts[0].split()) <= 16:
                first = parts[0]
            else:
                first = " ".join(words[:16])
        # Strip trailing dangling prepositions/conjunctions by whole word
        for _ in range(3):
            cleaned = re.sub(
                r"\s+(with|and|or|of|a|an|the|in|on|at|to|for|from|by|featuring|showing|having)$",
                "",
                first.rstrip(" ,;:-"),
                flags=re.I,
            )
            if cleaned == first:
                break
            first = cleaned
        if len(first.split()) >= 3:
            return first

    # Fallback for tools/weapons/critters without VLM summary_en
    name = str(sem.get("name_en") or "").strip()
    if not name:
        return None
    name = PROPER_NOUN_RE.sub("", name)
    name = re.sub(r"^(a|an|the)\s+", "", name, flags=re.I)
    name = re.sub(r"[^a-zA-Z0-9\s\-']", " ", name)
    name = re.sub(r"\s+", " ", name).strip().lower()
    if not name or len(name) < 3:
        return None
    bucket = _bucket_of(row)
    if bucket == "critters_pets":
        return f"standing stylized {name} figure"
    if bucket == "tools_weapons":
        return f"handheld {name} tool"
    return f"chunky {name}"


def build_caption(desc: str) -> str:
    caption = f"{TRIGGER_WORD}, a single {desc} {CAPTION_SUFFIX}"
    caption = re.sub(r"\s+", " ", caption).strip()
    return caption


def _shade(col: tuple[int, int, int], f: float) -> tuple[int, int, int, int]:
    return (
        min(255, int(col[0] * f)),
        min(255, int(col[1] * f)),
        min(255, int(col[2] * f)),
        255,
    )


def _apply_color_jitter(rgb: np.ndarray, rng: np.random.Generator, jitter: float) -> np.ndarray:
    if jitter <= 0.0 or rgb.size == 0:
        return rgb
    dh = float(rng.uniform(-jitter, jitter))
    ds = float(rng.uniform(-jitter * 0.8, jitter * 0.8))
    dv = float(rng.uniform(-jitter * 0.6, jitter * 0.6))
    out = rgb.copy()
    uniq, inv = np.unique(rgb, axis=0, return_inverse=True)
    shifted = np.empty_like(uniq)
    for i, (r, g, b) in enumerate(uniq):
        h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        nh = (h + dh) % 1.0
        ns = min(1.0, max(0.0, s + ds))
        nv = min(1.0, max(0.05, v + dv))
        nr, ng, nb = colorsys.hsv_to_rgb(nh, ns, nv)
        shifted[i] = (int(round(nr * 255)), int(round(ng * 255)), int(round(nb * 255)))
    out[:] = shifted[inv]
    return out


def render_iso_magenta(
    coords: np.ndarray,
    rgb: np.ndarray,
    *,
    size: int = 1024,
    span_frac: float = 0.72,
    flip_x: bool = False,
) -> Image.Image:
    """Render crisp 3/4 isometric flat-shaded voxel prop directly onto solid #FF00FF."""
    im = Image.new("RGBA", (size, size), MAGENTA + (255,))
    if coords.size == 0:
        return im
    c_arr = coords.copy()
    if flip_x:
        c_arr[:, 0] = c_arr[:, 0].max() - c_arr[:, 0]
    occ = {
        (int(a), int(b), int(c)): (int(col[0]), int(col[1]), int(col[2]))
        for (a, b, c), col in zip(c_arr, rgb)
    }
    bx = int(c_arr[:, 0].max() + 1)
    bz = int(c_arr[:, 2].max() + 1)
    hw = max(2.5, min(32.0, (size * 0.72) / max(1.0, float(bx + bz))))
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
    scale = (size * span_frac) / span
    ox = size / 2.0 - ((min_x + max_x) / 2.0) * scale
    oy = size / 2.0 - ((min_y + max_y) / 2.0) * scale

    draw = ImageDraw.Draw(im)
    w = hw * scale
    h = hh * scale
    v = vh * scale
    for a, b, c in order:
        col = occ[(a, b, c)]
        px, py = proj(a, b, c)
        cx = ox + px * scale
        cy = oy + py * scale
        if (a, b + 1, c) not in occ:
            draw.polygon([(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)], fill=_shade(col, 1.0))
        if (a, b, c + 1) not in occ:
            draw.polygon([(cx - w, cy), (cx, cy + h), (cx, cy + h + v), (cx - w, cy + v)], fill=_shade(col, 0.84))
        if (a + 1, b, c) not in occ:
            draw.polygon([(cx + w, cy), (cx, cy + h), (cx, cy + h + v), (cx + w, cy + v)], fill=_shade(col, 0.70))
    return im


def render_and_verify(
    qb_path: Path,
    *,
    size: int,
    rng: np.random.Generator,
    color_jitter: float,
) -> tuple[Image.Image, dict[str, Any]] | None:
    vox = _read_qb(qb_path, return_voxels=True)
    coords = vox["_coords"]
    rgb = vox["_rgb"]
    if coords.size == 0:
        return None
    if _has_magenta_risk({}, rgb):
        return None
    rgb_aug = _apply_color_jitter(rgb, rng, color_jitter)
    # Try primary span_frac, then adjust once if coverage is outside [0.24, 0.68]
    span_frac = float(rng.uniform(0.68, 0.75))
    flip_x = bool(rng.integers(0, 2))
    best: tuple[Image.Image, dict[str, Any]] | None = None
    for attempt in range(3):
        im = render_iso_magenta(coords, rgb_aug, size=size, span_frac=span_frac, flip_x=flip_x)
        keyed = key_magenta(im)
        gate = score_candidate(keyed, describe=None, subject="")
        cov = float(gate["metrics"]["fg_coverage"])
        if gate["hard_pass"] and 0.22 <= cov <= 0.70:
            return im, gate
        if cov < 0.22 and span_frac < 0.82:
            span_frac = min(0.82, span_frac * math.sqrt(0.32 / max(cov, 0.05)))
        elif cov > 0.70 and span_frac > 0.45:
            span_frac = max(0.45, span_frac * math.sqrt(0.55 / cov))
        else:
            break
    return best


def save_contact_sheet(images: list[Path], out_path: Path, thumb: int = 192) -> None:
    if not images:
        return
    cols = min(8, max(1, int(math.ceil(math.sqrt(len(images))))))
    rows = int(math.ceil(len(images) / cols))
    sheet = Image.new("RGB", (cols * thumb, rows * thumb), (32, 32, 38))
    for idx, img_path in enumerate(images):
        im = Image.open(img_path).convert("RGB").resize((thumb, thumb), Image.Resampling.BOX)
        r, c = divmod(idx, cols)
        sheet.paste(im, (c * thumb, r * thumb))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Gate-B-verified LoRA dataset from case_library.")
    parser.add_argument("--library", type=Path, default=Path("case_library"))
    parser.add_argument("--out", type=Path, default=Path("out/lora-dataset"))
    parser.add_argument("--target", type=int, default=64)
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--color-jitter", type=float, default=0.0, help="Optional subtle HSV jitter (e.g. 0.02)")
    args = parser.parse_args()

    index_path = args.library / "index.jsonl"
    if not index_path.is_file():
        raise SystemExit(f"index not found: {index_path}")

    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rng = np.random.default_rng(args.seed)

    # Group eligible candidates by bucket; deduplicate by model_sha256 and variant family
    buckets: dict[str, list[tuple[dict[str, Any], str]]] = {b: [] for b, _ in BUCKET_QUOTAS}
    seen_sha: set[str] = set()
    seen_family: set[str] = set()
    for row in rows:
        bucket = _bucket_of(row)
        if not bucket:
            continue
        cid = str(row.get("case_id") or "").lower()
        if any(tok in cid for tok in BAD_ID_TOKENS):
            continue
        sha = str(row.get("model_sha256") or "")
        if sha and sha in seen_sha:
            continue
        # Deduplicate near-identical variant families (e.g. wooden_bench_1 / wooden_bench_2)
        fam_tokens = [t for t in re.split(r"[^a-z]+", cid) if t and t not in {"amberstone", "wooden", "wood", "stone", "clay", "simple", "fine", "comfy", "mean", "basic", "rc", "na"}]
        fam_key = (bucket, fam_tokens[0] if fam_tokens else cid)
        if fam_key in seen_family:
            continue
        if not _geometry_ok(row):
            continue
        if _has_magenta_risk(row):
            continue
        desc = _clean_description(row)
        if not desc:
            continue
        qb_rel = (row.get("files") or {}).get("model_qb")
        if not qb_rel or not (args.library / qb_rel).is_file():
            continue
        if sha:
            seen_sha.add(sha)
        seen_family.add(fam_key)
        buckets[bucket].append((row, desc))

    # Prioritize VLM-enriched descriptions first, then shuffle within each tier for diversity
    for b, items in buckets.items():
        vlm = [x for x in items if (x[0].get("semantics") or {}).get("summary_en")]
        meta = [x for x in items if not (x[0].get("semantics") or {}).get("summary_en")]
        rng.shuffle(vlm)
        rng.shuffle(meta)
        buckets[b] = vlm + meta

    # Scale quotas proportionally if --target != 64
    base_total = sum(q for _, q in BUCKET_QUOTAS)
    quotas = {
        b: max(1, int(round(q * args.target / base_total))) for b, q in BUCKET_QUOTAS
    }

    train_dir = args.out / "train"
    train_dir.mkdir(parents=True, exist_ok=True)
    # Clean previous png/txt in train_dir so counts stay exact
    for old in list(train_dir.glob("*.png")) + list(train_dir.glob("*.txt")):
        old.unlink()

    accepted: list[dict[str, Any]] = []
    accepted_paths: list[Path] = []
    accepted_counts: Counter[str] = Counter()
    rejected_gate = 0

    def try_add(bucket: str, row: dict[str, Any], desc: str) -> bool:
        nonlocal rejected_gate
        qb_path = args.library / (row.get("files") or {})["model_qb"]
        res = render_and_verify(qb_path, size=args.size, rng=rng, color_jitter=args.color_jitter)
        if res is None:
            rejected_gate += 1
            return False
        im, gate = res
        idx = len(accepted) + 1
        stem = f"{idx:04d}"
        png_path = train_dir / f"{stem}.png"
        txt_path = train_dir / f"{stem}.txt"
        caption = build_caption(desc)
        im.convert("RGB").save(png_path, format="PNG", optimize=True)
        txt_path.write_text(caption + "\n", encoding="utf-8")
        accepted_paths.append(png_path)
        accepted_counts[bucket] += 1
        accepted.append(
            {
                "id": stem,
                "bucket": bucket,
                "case_id": row.get("case_id"),
                "category": row.get("category"),
                "caption": caption,
                "word_count": len(caption.split()),
                "gate": gate,
            }
        )
        return True

    # Pass 1: fill per-bucket quotas
    leftovers: list[tuple[str, dict[str, Any], str]] = []
    for bucket, _ in BUCKET_QUOTAS:
        quota = quotas[bucket]
        for row, desc in buckets[bucket]:
            if accepted_counts[bucket] >= quota or len(accepted) >= args.target:
                leftovers.append((bucket, row, desc))
                continue
            try_add(bucket, row, desc)

    # Pass 2: top up to --target from leftovers if any bucket fell short
    for bucket, row, desc in leftovers:
        if len(accepted) >= args.target:
            break
        try_add(bucket, row, desc)

    sheet_path = args.out / "preview_grid.png"
    save_contact_sheet(accepted_paths, sheet_path)

    covs = [a["gate"]["metrics"]["fg_coverage"] for a in accepted]
    words = [a["word_count"] for a in accepted]
    manifest = {
        "target": args.target,
        "accepted": len(accepted),
        "rejected_gate": rejected_gate,
        "hard_pass_rate": 1.0 if accepted else 0.0,
        "buckets": dict(accepted_counts),
        "fg_coverage_range": [round(min(covs), 4), round(max(covs), 4)] if covs else [],
        "caption_words_range": [min(words), max(words)] if words else [],
        "samples": accepted,
    }
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(
        json.dumps(
            {
                k: v
                for k, v in manifest.items()
                if k != "samples"
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
