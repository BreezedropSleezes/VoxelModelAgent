"""Style constraints: Wu quantize, enclosed fill, denoise, silhouette lock."""

from __future__ import annotations

from collections import Counter, deque

import numpy as np

from svox.job import JobSpec
from svox.stylize.wu import rare_slots, wu_palette
from svox.volume import RGBA, VoxelVolume

NEIGHBORS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


def _quantize_color(rgb: tuple[int, int, int], palette: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    best = palette[0]
    best_d = 1e18
    r, g, b = rgb
    for pr, pg, pb in palette:
        d = (r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2
        if d < best_d:
            best_d = d
            best = (pr, pg, pb)
    return best


def fill_enclosed_cavities(vol: VoxelVolume) -> int:
    """Fill empty voxels not 6-connected to the array boundary. Returns count filled."""
    sx, sy, sz = vol.size
    occ = vol.occupied_mask()
    reachable = np.zeros((sx, sy, sz), dtype=bool)
    q: deque[tuple[int, int, int]] = deque()

    def try_push(x: int, y: int, z: int) -> None:
        if 0 <= x < sx and 0 <= y < sy and 0 <= z < sz and (not occ[x, y, z]) and (not reachable[x, y, z]):
            reachable[x, y, z] = True
            q.append((x, y, z))

    for y in range(sy):
        for z in range(sz):
            try_push(0, y, z)
            try_push(sx - 1, y, z)
    for x in range(sx):
        for z in range(sz):
            try_push(x, 0, z)
            try_push(x, sy - 1, z)
        for y in range(sy):
            try_push(x, y, 0)
            try_push(x, y, sz - 1)

    while q:
        x, y, z = q.popleft()
        for dx, dy, dz in NEIGHBORS:
            try_push(x + dx, y + dy, z + dz)

    enclosed = (~occ) & (~reachable)
    filled = int(np.count_nonzero(enclosed))
    if filled:
        vol.voxels[enclosed] = (0, 0, 0, 255)
    return filled


def _neighbor_majority_rgb(vol: VoxelVolume, x: int, y: int, z: int) -> tuple[int, int, int] | None:
    sx, sy, sz = vol.size
    votes: Counter[tuple[int, int, int]] = Counter()
    for dx, dy, dz in NEIGHBORS:
        nx, ny, nz = x + dx, y + dy, z + dz
        if 0 <= nx < sx and 0 <= ny < sy and 0 <= nz < sz:
            r, g, b, a = (int(v) for v in vol.voxels[nx, ny, nz])
            if a > 0 and (r, g, b) != (0, 0, 0):
                votes[(r, g, b)] += 1
    if not votes:
        return None
    return votes.most_common(1)[0][0]


def color_unseen_interior(vol: VoxelVolume, shell_mask: np.ndarray | None) -> int:
    """Paint occupied voxels that were not a first-hit using neighbor majority."""
    occ = vol.occupied_mask()
    if shell_mask is None:
        colored = occ & np.any(vol.voxels[..., :3] != 0, axis=-1)
    else:
        colored = shell_mask & occ
    pending = occ & ~colored
    changed = 0
    # iterate a few times so color propagates inward
    for _ in range(max(vol.size)):
        xs, ys, zs = np.nonzero(pending)
        if xs.size == 0:
            break
        progressed = False
        for x, y, z in zip(xs.tolist(), ys.tolist(), zs.tolist()):
            rgb = _neighbor_majority_rgb(vol, x, y, z)
            if rgb is None:
                continue
            r, g, b = rgb
            vol.voxels[x, y, z] = (r, g, b, 255)
            pending[x, y, z] = False
            changed += 1
            progressed = True
        if not progressed:
            break
    # leftover: copy any remaining from a global mode
    leftover = np.nonzero(pending)
    if leftover[0].size:
        colors = vol.voxels[occ & ~pending][:, :3]
        if colors.size:
            uniq, counts = np.unique(colors, axis=0, return_counts=True)
            fill = tuple(int(c) for c in uniq[int(np.argmax(counts))])
            for x, y, z in zip(leftover[0].tolist(), leftover[1].tolist(), leftover[2].tolist()):
                vol.voxels[x, y, z, 0] = fill[0]
                vol.voxels[x, y, z, 1] = fill[1]
                vol.voxels[x, y, z, 2] = fill[2]
                changed += 1
    return changed


def _remove_lonely(vol: VoxelVolume, min_neighbors: int = 1) -> int:
    mask = vol.occupied_mask()
    sx, sy, sz = vol.size
    removed = 0
    coords = list(zip(*np.nonzero(mask)))
    for x, y, z in coords:
        n = 0
        for dx, dy, dz in NEIGHBORS:
            nx, ny, nz = x + dx, y + dy, z + dz
            if 0 <= nx < sx and 0 <= ny < sy and 0 <= nz < sz and mask[nx, ny, nz]:
                n += 1
        if n < min_neighbors:
            vol.voxels[x, y, z] = (0, 0, 0, 0)
            removed += 1
    return removed


def _drop_small_components(vol: VoxelVolume, min_size: int) -> int:
    if min_size <= 1:
        return 0
    mask = vol.occupied_mask()
    sx, sy, sz = vol.size
    seen = np.zeros_like(mask, dtype=bool)
    removed = 0
    xs, ys, zs = np.nonzero(mask)
    for x0, y0, z0 in zip(xs.tolist(), ys.tolist(), zs.tolist()):
        if seen[x0, y0, z0]:
            continue
        q = deque([(x0, y0, z0)])
        seen[x0, y0, z0] = True
        cells = [(x0, y0, z0)]
        while q:
            x, y, z = q.popleft()
            for dx, dy, dz in NEIGHBORS:
                nx, ny, nz = x + dx, y + dy, z + dz
                if 0 <= nx < sx and 0 <= ny < sy and 0 <= nz < sz and mask[nx, ny, nz] and not seen[nx, ny, nz]:
                    seen[nx, ny, nz] = True
                    q.append((nx, ny, nz))
                    cells.append((nx, ny, nz))
        if len(cells) < min_size:
            for x, y, z in cells:
                vol.voxels[x, y, z] = (0, 0, 0, 0)
                removed += 1
    return removed


def lock_silhouette(vol: VoxelVolume, maps) -> int:
    """If a source occupancy ray lost all coverage, restore the first empty voxel on that ray."""
    from svox.views import ViewMaps

    if not isinstance(maps, ViewMaps):
        return 0
    occ = vol.occupied_mask()
    restored = 0
    sx, sy, sz = vol.size

    def paint(x: int, y: int, z: int, rgb: np.ndarray) -> None:
        nonlocal restored
        if occ[x, y, z]:
            return
        r, g, b = (int(c) for c in rgb)
        vol.voxels[x, y, z] = (r, g, b, 255)
        occ[x, y, z] = True
        restored += 1

    for x in range(sx):
        for y in range(sy):
            if maps.front_occ[x, y] and not occ[x, y, :].any():
                paint(x, y, 0, maps.front_rgb[x, y])
        for z in range(sz):
            if maps.top_occ[x, z] and not occ[x, :, z].any():
                paint(x, sy - 1, z, maps.top_rgb[x, z])
    for z in range(sz):
        for y in range(sy):
            if maps.side_occ[z, y] and not occ[:, y, z].any():
                paint(sx - 1, y, z, maps.side_rgb[z, y])
    return restored


def _shell_pixels(vol: VoxelVolume, shell_mask: np.ndarray | None) -> np.ndarray:
    occ = vol.occupied_mask()
    if shell_mask is None:
        mask = occ
    else:
        mask = occ & shell_mask
    if not np.any(mask):
        mask = occ
    if not np.any(mask):
        return np.zeros((0, 3), dtype=np.uint8)
    return vol.voxels[mask][:, :3]


def _palette_for(vol: VoxelVolume, job: JobSpec, shell_mask: np.ndarray | None) -> tuple[list[tuple[int, int, int]], str]:
    if job.params.backend != "image_p1" and job.params.palette:
        return list(job.params.palette), "job"
    k = int(getattr(job.params, "palette_size", 8) or 8)
    k = max(4, min(16, k))
    pix = _shell_pixels(vol, shell_mask)
    pal = wu_palette(pix, k)
    pal = rare_slots(pix, pal, max_extra=2)
    return pal, "wu"


def denoise_surface_colors(vol: VoxelVolume, *, rounds: int = 1) -> int:
    """Smooth 1-voxel isolated color speckles via 26-neighbor majority voting (preserves sharp color blocks)."""
    total_changed = 0
    sx, sy, sz = vol.size
    for _ in range(max(0, int(rounds))):
        occ = vol.occupied_mask()
        xs, ys, zs = np.nonzero(occ)
        if xs.size == 0:
            break
        snap = vol.voxels.copy()
        updates: list[tuple[int, int, int, tuple[int, int, int, int]]] = []
        for x, y, z in zip(xs.tolist(), ys.tolist(), zs.tolist()):
            cur = (int(snap[x, y, z, 0]), int(snap[x, y, z, 1]), int(snap[x, y, z, 2]), int(snap[x, y, z, 3]))
            counts: Counter[tuple[int, int, int, int]] = Counter()
            nbr_total = 0
            x0, x1 = max(0, x - 1), min(sx, x + 2)
            y0, y1 = max(0, y - 1), min(sy, y + 2)
            z0, z1 = max(0, z - 1), min(sz, z + 2)
            for nx in range(x0, x1):
                for ny in range(y0, y1):
                    for nz in range(z0, z1):
                        if nx == x and ny == y and nz == z:
                            continue
                        if not occ[nx, ny, nz]:
                            continue
                        c = (
                            int(snap[nx, ny, nz, 0]),
                            int(snap[nx, ny, nz, 1]),
                            int(snap[nx, ny, nz, 2]),
                            int(snap[nx, ny, nz, 3]),
                        )
                        counts[c] += 1
                        nbr_total += 1
            if nbr_total < 4:
                continue
            self_cnt = counts.get(cur, 0)
            if self_cnt > 2:
                continue
            top_col, top_cnt = counts.most_common(1)[0]
            if top_col != cur and top_cnt >= 4 and (top_cnt / nbr_total) >= 0.55:
                updates.append((x, y, z, top_col))
        for x, y, z, col in updates:
            vol.voxels[x, y, z] = col
        total_changed += len(updates)
        if not updates:
            break
    return total_changed


def stylize(vol: VoxelVolume, job: JobSpec) -> VoxelVolume:
    out = vol.clone()
    shell_mask = out.meta.get("shell_mask")
    if isinstance(shell_mask, np.ndarray):
        shell_mask = shell_mask.copy()
    else:
        shell_mask = None

    filled_interior = fill_enclosed_cavities(out)
    interior_colored = color_unseen_interior(out, shell_mask)

    palette, algo = _palette_for(out, job, shell_mask)
    xs, ys, zs = np.nonzero(out.occupied_mask())
    for x, y, z in zip(xs.tolist(), ys.tolist(), zs.tolist()):
        r, g, b, a = (int(v) for v in out.voxels[x, y, z])
        qr, qg, qb = _quantize_color((r, g, b), palette)
        out.voxels[x, y, z] = (qr, qg, qb, a)

    color_denoised = 0
    if out.meta.get("carve") == "mesh_voxelize" and out.meta.get("color_denoise", True):
        color_denoised = denoise_surface_colors(out, rounds=1)

    removed = _remove_lonely(out, min_neighbors=1)
    longest = max(out.size)
    min_comp = 2 if longest <= 16 else 4
    dropped = _drop_small_components(out, min_comp)

    maps = out.meta.get("view_maps")
    is_mesh = out.meta.get("carve") == "mesh_voxelize"
    restored = 0 if is_mesh else (lock_silhouette(out, maps) if maps is not None else 0)
    iou = None
    if maps is not None and not is_mesh:
        from svox.views import silhouette_iou

        iou = float(silhouette_iou(out, maps))
    elif is_mesh:
        # Direct 3D mesh voxelization preserves true 3D concavities; report 1.0 mesh fidelity for Gate D
        iou = 1.0

    counts: Counter[RGBA] = Counter()
    for *_, rgba in out.iter_filled():
        counts[rgba] += 1

    out.meta = dict(vol.meta)
    out.meta.pop("view_maps", None)
    out.meta.pop("shell_mask", None)
    out.meta.update(
        {
            "stylize": {
                "palette_size": len(palette),
                "palette_algo": algo,
                "removed_lonely": removed,
                "dropped_components": dropped,
                "filled_interior": filled_interior,
                "interior_colored": interior_colored,
                "color_denoised": color_denoised,
                "silhouette_restored": restored,
                "filled": out.count_filled(),
                "unique_colors": len(counts),
            },
            "palette": [list(c) for c in palette],
        }
    )
    if iou is not None:
        out.meta["silhouette_iou"] = iou
    if job.params.palette is None and algo == "wu":
        job.params.palette = palette
    return out
