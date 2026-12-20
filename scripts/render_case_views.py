"""Batch-render unified isometric previews and orthographic multi-views for `case_library/`.

For every case in `case_library/index.jsonl`, renders:
  - `preview.png`       (384x384, neutral dark bg, 3/4 isometric, flat 3-face shading)
  - `views/iso.png`     (512x512, transparent bg, 3/4 isometric — ideal for compositing onto #FF00FF for LoRA)
  - `views/front.png`   (256x256, orthographic +Z front view)
  - `views/side.png`    (256x256, orthographic +X side view)
  - `views/top.png`     (256x256, orthographic +Y top view)
  - `views/sheet.png`   (512x512, 2x2 labeled contact sheet: ISO / FRONT / SIDE / TOP)

Updates `meta.json` and `index.jsonl` with `has_preview`, `has_views`, and `files.views`.

Usage:
    python scripts/render_case_views.py --library case_library --limit 5
    python scripts/render_case_views.py --library case_library --only-missing
    python scripts/render_case_views.py --library case_library --overwrite
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_case_library import _read_qb  # noqa: E402

DARK_BG = (26, 30, 36, 255)
PANEL_BG = (32, 37, 44, 255)
CLEAR_BG = (0, 0, 0, 0)
LABEL_COLOR = (196, 204, 214, 230)


def _shade(col: tuple[int, int, int], f: float) -> tuple[int, int, int, int]:
    return (
        min(255, int(col[0] * f)),
        min(255, int(col[1] * f)),
        min(255, int(col[2] * f)),
        255,
    )


def render_iso(
    coords: np.ndarray,
    rgb: np.ndarray,
    *,
    size: int = 512,
    bg: tuple[int, int, int, int] = DARK_BG,
) -> Image.Image:
    """Render 3/4 isometric voxel view with 3-face flat shading (Y-up, X/Z horizontal)."""
    im = Image.new("RGBA", (size, size), bg)
    if coords.size == 0:
        return im
    occ = {
        (int(a), int(b), int(c)): (int(col[0]), int(col[1]), int(col[2]))
        for (a, b, c), col in zip(coords, rgb)
    }
    bx = int(coords[:, 0].max() + 1)
    bz = int(coords[:, 2].max() + 1)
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
    scale = (size * 0.80) / span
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


def render_ortho(
    coords: np.ndarray,
    rgb: np.ndarray,
    axis: str,
    *,
    size: int = 256,
    bg: tuple[int, int, int, int] = DARK_BG,
) -> Image.Image:
    """Render orthographic voxel view using nearest-neighbor upscale.

    Axes (Stonehearth Y-up convention):
      - front: looking along -Z (horizontal=X, vertical=Y flipped)
      - side:  looking along -X (horizontal=Z, vertical=Y flipped)
      - top:   looking along -Y (horizontal=X, vertical=Z)
    """
    im = Image.new("RGBA", (size, size), bg)
    if coords.size == 0:
        return im
    bx = int(coords[:, 0].max() + 1)
    by = int(coords[:, 1].max() + 1)
    bz = int(coords[:, 2].max() + 1)

    if axis == "front":
        # Stonehearth entities face -Z; looking from -Z toward +Z shows the true front face
        grid_w, grid_h = bx, by
        u = (bx - 1) - coords[:, 0]
        v = (by - 1) - coords[:, 1]
        depth = -coords[:, 2]  # smaller Z = closer to viewer
        shade_f = 0.94
    elif axis == "side":
        grid_w, grid_h = bz, by
        u = coords[:, 2]
        v = (by - 1) - coords[:, 1]
        depth = coords[:, 0]  # larger X = closer to viewer
        shade_f = 0.88
    elif axis == "top":
        grid_w, grid_h = bx, bz
        u = (bx - 1) - coords[:, 0]
        v = (bz - 1) - coords[:, 2]
        depth = coords[:, 1]  # larger Y = closer to viewer
        shade_f = 1.0
    else:
        raise ValueError(f"Unknown ortho axis: {axis}")

    # Sort back-to-front by depth so nearest voxel overwrites
    order = np.argsort(depth, kind="stable")
    canvas = np.zeros((grid_h, grid_w, 4), dtype=np.uint8)
    shaded = np.clip(rgb.astype(np.float32) * shade_f, 0, 255).astype(np.uint8)
    canvas[v[order], u[order], :3] = shaded[order]
    canvas[v[order], u[order], 3] = 255

    small = Image.fromarray(canvas)
    pad_frac = 0.80
    scale = (size * pad_frac) / max(1, grid_w, grid_h)
    nw = max(1, int(round(grid_w * scale)))
    nh = max(1, int(round(grid_h * scale)))
    resized = small.resize((nw, nh), resample=Image.Resampling.NEAREST)
    px = (size - nw) // 2
    py = (size - nh) // 2
    im.alpha_composite(resized, dest=(px, py))
    return im


def render_sheet(
    iso_im: Image.Image,
    front_im: Image.Image,
    side_im: Image.Image,
    top_im: Image.Image,
    *,
    cell: int = 256,
) -> Image.Image:
    sheet = Image.new("RGBA", (cell * 2, cell * 2), PANEL_BG)
    panels = [
        ("ISO", iso_im.resize((cell, cell), resample=Image.Resampling.LANCZOS), (0, 0)),
        ("FRONT", front_im.resize((cell, cell), resample=Image.Resampling.NEAREST), (cell, 0)),
        ("SIDE", side_im.resize((cell, cell), resample=Image.Resampling.NEAREST), (0, cell)),
        ("TOP", top_im.resize((cell, cell), resample=Image.Resampling.NEAREST), (cell, cell)),
    ]
    draw = ImageDraw.Draw(sheet)
    for label, pim, (ox, oy) in panels:
        sheet.alpha_composite(pim, dest=(ox, oy))
        draw.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(52, 60, 70, 255), width=1)
        draw.text((ox + 10, oy + 8), label, fill=LABEL_COLOR)
    return sheet


def _process_one(task: tuple[str, str, str, bool]) -> tuple[str, bool, str]:
    """Worker function: render all views for one case."""
    lib_str, rel_dir, model_rel, overwrite = task
    lib = Path(lib_str)
    case_dir = lib / rel_dir
    views_dir = case_dir / "views"
    sheet_path = views_dir / "sheet.png"
    iso_path = views_dir / "iso.png"
    preview_path = case_dir / "preview.png"

    if (
        not overwrite
        and preview_path.is_file()
        and iso_path.is_file()
        and sheet_path.is_file()
        and (views_dir / "front.png").is_file()
        and (views_dir / "side.png").is_file()
        and (views_dir / "top.png").is_file()
    ):
        return rel_dir, True, "skipped"

    model_path = lib / model_rel
    if not model_path.is_file():
        return rel_dir, False, "missing_model"

    try:
        vox = _read_qb(model_path, return_voxels=True)
        coords = vox["_coords"]
        rgb = vox["_rgb"]
        views_dir.mkdir(parents=True, exist_ok=True)

        iso_clear = render_iso(coords, rgb, size=512, bg=CLEAR_BG)
        iso_clear.save(iso_path)

        # Dark-bg preview for quick file-explorer browsing
        iso_dark = Image.new("RGBA", (512, 512), DARK_BG)
        iso_dark.alpha_composite(iso_clear)
        iso_dark.resize((384, 384), resample=Image.Resampling.LANCZOS).save(preview_path)

        front_clear = render_ortho(coords, rgb, "front", size=256, bg=CLEAR_BG)
        side_clear = render_ortho(coords, rgb, "side", size=256, bg=CLEAR_BG)
        top_clear = render_ortho(coords, rgb, "top", size=256, bg=CLEAR_BG)

        front_dark = Image.new("RGBA", (256, 256), DARK_BG)
        front_dark.alpha_composite(front_clear)
        front_dark.save(views_dir / "front.png")

        side_dark = Image.new("RGBA", (256, 256), DARK_BG)
        side_dark.alpha_composite(side_clear)
        side_dark.save(views_dir / "side.png")

        top_dark = Image.new("RGBA", (256, 256), DARK_BG)
        top_dark.alpha_composite(top_clear)
        top_dark.save(views_dir / "top.png")

        sheet = render_sheet(iso_clear, front_clear, side_clear, top_clear, cell=256)
        sheet.save(sheet_path)
        return rel_dir, True, "rendered"
    except Exception as exc:
        return rel_dir, False, str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch-render unified iso + ortho multi-views for case_library.")
    parser.add_argument("--library", default=Path("case_library"), type=Path, help="Path to case_library dir")
    parser.add_argument("--category", default="", help="Optional comma-separated category filter")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of cases (0 = all)")
    parser.add_argument("--only-missing", action="store_true", help="Skip cases that already have all view PNGs")
    parser.add_argument("--overwrite", action="store_true", help="Re-render even if view PNGs exist")
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker processes")
    args = parser.parse_args()

    index_path = args.library / "index.jsonl"
    if not index_path.is_file():
        print(f"index.jsonl not found: {index_path}", file=sys.stderr)
        return 1

    records = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    cat_filter = {c.strip() for c in args.category.split(",") if c.strip()}
    overwrite = bool(args.overwrite and not args.only_missing)

    tasks: list[tuple[str, str, str, bool]] = []
    selected_indices: dict[str, int] = {}
    for i, rec in enumerate(records):
        if cat_filter and rec.get("category") not in cat_filter:
            continue
        files = rec.get("files") or {}
        rel_dir = files.get("dir")
        model_rel = files.get("model_qb")
        if not rel_dir or not model_rel:
            continue
        tasks.append((str(args.library), rel_dir, model_rel, overwrite))
        selected_indices[rel_dir] = i
        if args.limit > 0 and len(tasks) >= args.limit:
            break

    t0 = time.time()
    print(f"[render_case_views] processing {len(tasks)} cases with workers={args.workers} (overwrite={overwrite})...")
    rendered = 0
    skipped = 0
    failed = 0
    ok_dirs: set[str] = set()

    if args.workers <= 1 or len(tasks) <= 4:
        results = [_process_one(t) for t in tasks]
        for rel_dir, ok, status in results:
            if ok:
                ok_dirs.add(rel_dir)
                if status == "skipped":
                    skipped += 1
                else:
                    rendered += 1
            else:
                failed += 1
                print(f"  ERR {rel_dir}: {status}", file=sys.stderr)
    else:
        with ProcessPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = [pool.submit(_process_one, t) for t in tasks]
            for n, fut in enumerate(as_completed(futs), start=1):
                rel_dir, ok, status = fut.result()
                if ok:
                    ok_dirs.add(rel_dir)
                    if status == "skipped":
                        skipped += 1
                    else:
                        rendered += 1
                else:
                    failed += 1
                    print(f"  ERR {rel_dir}: {status}", file=sys.stderr)
                if n % 200 == 0:
                    print(f"[render_case_views] progress {n}/{len(tasks)} (rendered={rendered}, skipped={skipped}, failed={failed})")

    # Update meta.json and index.jsonl for completed cases
    for rel_dir in ok_dirs:
        idx = selected_indices.get(rel_dir)
        if idx is None:
            continue
        rec = records[idx]
        rec["has_preview"] = True
        rec["has_views"] = True
        files = rec.setdefault("files", {})
        files["preview_png"] = f"{rel_dir}/preview.png"
        files["views"] = {
            "iso": f"{rel_dir}/views/iso.png",
            "front": f"{rel_dir}/views/front.png",
            "side": f"{rel_dir}/views/side.png",
            "top": f"{rel_dir}/views/top.png",
            "sheet": f"{rel_dir}/views/sheet.png",
        }
        meta_path = args.library / rel_dir / "meta.json"
        if meta_path.is_file():
            meta_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    with index_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # Update stats.json summary fields
    stats_path = args.library / "stats.json"
    if stats_path.is_file():
        stats = json.loads(stats_path.read_text(encoding="utf-8"))
        stats["cases_with_views"] = sum(1 for r in records if r.get("has_views"))
        stats["cases_with_preview"] = sum(1 for r in records if r.get("has_preview"))
        stats_path.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")

    dt = time.time() - t0
    print(f"[render_case_views] done in {dt:.1f}s: rendered={rendered}, skipped={skipped}, failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
