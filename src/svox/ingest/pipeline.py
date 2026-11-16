"""Deterministic ingest: magic, EXIF, sRGB, routes, Gate A (one question)."""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from svox.ingest.bundle import (
    SCHEMA,
    Artifact,
    Assignment,
    ImageInfo,
    IngestFile,
    InputBundle,
    Intent,
    Question,
    Rejection,
    SourceInfo,
)

Image.MAX_IMAGE_PIXELS = 16_777_216

MAX_VISUAL_FILES = 6
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_MESH_BYTES = 20 * 1024 * 1024
MAX_REQUEST_BYTES = 32 * 1024 * 1024
MAX_EDGE = 8192
MAX_PIXELS = 16_777_216
PROMPT_MAX = 2000
NEGATIVE_MAX = 500
CANON_LONG_EDGE = 2048

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
GIF_MAGICS = (b"GIF87a", b"GIF89a")
GLB_MAGIC = b"glTF"
VOX_MAGIC = b"VOX "
ZIP_MAGIC = b"PK\x03\x04"
PDF_MAGIC = b"%PDF"
SVG_HEAD = b"<svg"
WEBP_RIFF = b"RIFF"
WEBP_TYPE = b"WEBP"

VOXEL_SUFFIXES = {".qb", ".qbt", ".vox", ".qbcl"}
MESH_SUFFIXES = {".glb", ".gltf", ".obj"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif"}
VIDEO_SUFFIXES = {".gif", ".apng", ".mp4", ".webm", ".mov"}
REJECT_SUFFIXES = {".svg", ".pdf", ".psd", ".zip", ".exe", ".dll", ".bin"}

SLOT_ROLES = {"front": "ortho_front", "side": "ortho_side", "top": "ortho_top"}

CATEGORY_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "item": (10, 10, 10),
    "prop": (16, 16, 16),
    "plant": (12, 20, 12),
    "animal": (32, 24, 40),
    "unknown": (16, 16, 16),
}

BUILDING_EN = frozenset(
    {
        "cottage",
        "house",
        "tavern",
        "building",
        "wall",
        "roof",
        "architecture",
        "cabin",
        "barn",
        "castle",
        "interior",
    }
)
BUILDING_ZH = (
    "酒馆",
    "房屋",
    "房子",
    "建筑",
    "城墙",
    "屋顶",
    "谷仓",
    "室内",
    "小屋",
    "木屋",
    "客栈",
    "城堡",
    "cottage",
)

INJECTION_RE = re.compile(
    r"(ignore[-_\s]+(all[-_\s]+)?(previous|prior)[-_\s]+(instructions|prompts)"
    r"|you\s+are\s+now"
    r"|system\s+prompt"
    r"|忽略(以上|之前|先前)"
    r"|无视(以上|之前)(指令|规则))",
    re.I,
)
SHAPED_RE = re.compile(
    r"((房子|房屋|小屋|house|cottage).{0,12}(形状|样子|造型|shaped)"
    r"|(形状|样子|造型|shaped).{0,12}(房子|房屋|house|cottage))",
    re.I,
)
CATEGORY_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("plant", ("胡萝卜", "carrot", "植物", "叶子", "花", "树苗", "plant", "leaf")),
    ("animal", ("动物", "兔子", "猫", "狗", "鸟", "animal", "rabbit", "cat", "dog")),
    ("item", ("食物", "碗", "锅", "stew", "汤", "手持", "工具")),
    ("prop", ("箱子", "crate", "篮子", "basket", "道具", "家具")),
]


class _Reject(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def ingest(
    *,
    job_id: str,
    jobs_root: str | Path,
    prompt: str = "",
    negative: str = "",
    files: list[IngestFile] | None = None,
    seed: int | None = None,
    size: tuple[int, int, int] | None = None,
    category: str | None = None,
    palette: list[tuple[int, int, int]] | None = None,
) -> InputBundle:
    files = list(files or [])
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    bundle_id = "bun_" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:10]
    jobs_root = Path(jobs_root)
    job_dir = jobs_root / job_id
    canonical_dir = job_dir / "ingest" / "canonical"
    flags: list[str] = []

    prompt_clean, inj_prompt = _clean_text(prompt, PROMPT_MAX)
    negative_clean, inj_neg = _clean_text(negative, NEGATIVE_MAX)
    injection = inj_prompt or inj_neg
    for f in files:
        if INJECTION_RE.search(f.filename or ""):
            injection = True

    try:
        _check_quota(files)
        _reject_urls_in_files(files)
        building = _building_verdict(prompt_clean)
        if building == "reject":
            raise _Reject("BUILDING", "architectural / building subjects are out of scope")
        cat = _category_hint(category, prompt_clean)
        artifacts = _materialize_files(files, job_id=job_id, canonical_dir=canonical_dir)
        intent = Intent(
            prompt=prompt_clean,
            negative=negative_clean,
            category_hint=cat,
            size=CATEGORY_DEFAULTS[cat],
            size_source="category_default",
            seed=int(seed if seed is not None else 42) & 0xFFFFFFFF,
            palette_mode="prefer" if palette else "extract",
            palette=list(palette or []),
        )
        if size is not None:
            _validate_size(size)
            intent.size = size
            intent.size_source = "user"
        status, route, questions, extra_flags, rejection = _route(
            intent, artifacts, building_ask=(building == "ask")
        )
        flags.extend(extra_flags)
        if status != "rejected":
            _apply_size_from_views(intent, artifacts, route)
    except _Reject as exc:
        artifacts = []
        intent = Intent(prompt=prompt_clean, negative=negative_clean, seed=int(seed or 42) & 0xFFFFFFFF)
        status, route, questions, rejection = (
            "rejected",
            "rejected",
            [],
            Rejection(code=exc.code, message=exc.message),
        )

    bundle = InputBundle(
        schema=SCHEMA,
        bundle_id=bundle_id,
        job_id=job_id,
        created_at=created,
        intent=intent,
        artifacts=artifacts,
        status=status,
        route=route,
        questions=questions[:1],
        quality_flags=flags,
        rejection=rejection,
        injection_flag=injection,
    )
    bundle.write(job_dir / "input_bundle.json")
    return bundle


def _check_quota(files: list[IngestFile]) -> None:
    if len(files) > MAX_VISUAL_FILES:
        raise _Reject("TOO_MANY_FILES", f"at most {MAX_VISUAL_FILES} visual files")
    total = sum(len(f.data) for f in files)
    if total > MAX_REQUEST_BYTES:
        raise _Reject("TOO_LARGE", f"request exceeds {MAX_REQUEST_BYTES} bytes")


def _reject_urls_in_files(files: list[IngestFile]) -> None:
    for f in files:
        name = (f.filename or "").lower()
        if name.startswith(("http://", "https://", "file://")):
            raise _Reject("UNSUPPORTED_TYPE", "remote URLs are not fetched")


def _clean_text(text: str, limit: int) -> tuple[str, bool]:
    raw = text or ""
    injection = bool(INJECTION_RE.search(raw))
    nfc = unicodedata.normalize("NFC", raw)
    cleaned = "".join(ch for ch in nfc if unicodedata.category(ch) not in {"Cf", "Cc"} or ch in "\n\t")
    cleaned = cleaned.replace("\u200b", "").replace("\u200e", "").replace("\u200f", "")
    if len(cleaned) > limit:
        cleaned = cleaned[:limit]
    return cleaned.strip(), injection


def _building_verdict(prompt: str) -> str:
    if not prompt:
        return "ok"
    if SHAPED_RE.search(prompt):
        return "ask"
    lower = prompt.lower()
    tokens = set(re.findall(r"[a-z]+", lower))
    if tokens & BUILDING_EN:
        return "reject"
    if any(word in prompt for word in BUILDING_ZH):
        return "reject"
    return "ok"


def _category_hint(explicit: str | None, prompt: str) -> str:
    if explicit in CATEGORY_DEFAULTS:
        return explicit
    blob = prompt.lower()
    for cat, keys in CATEGORY_RULES:
        if any(k.lower() in blob or k in prompt for k in keys):
            return cat
    return "unknown"


def _validate_size(size: tuple[int, int, int]) -> None:
    if len(size) != 3 or any(p < 1 or p > 64 for p in size):
        raise _Reject("TOO_LARGE", f"size axes must be in 1..64, got {size}")


def _sniff(data: bytes, filename: str) -> str:
    name = (filename or "").lower()
    suffix = Path(name).suffix
    if suffix in VOXEL_SUFFIXES or data.startswith(VOX_MAGIC) or _looks_like_qb(data, suffix):
        return "voxel"
    if suffix in VIDEO_SUFFIXES or data.startswith(GIF_MAGICS):
        return "video"
    if suffix in REJECT_SUFFIXES or data.startswith((ZIP_MAGIC, PDF_MAGIC)) or data.lstrip().lower().startswith(SVG_HEAD):
        return "reject"
    if data.startswith(GLB_MAGIC) or suffix in {".glb", ".gltf"}:
        return "glb"
    if suffix == ".obj" or _looks_like_obj(data):
        return "obj"
    if data.startswith(PNG_MAGIC):
        return "png"
    if data.startswith(JPEG_MAGIC):
        return "jpeg"
    if data.startswith(WEBP_RIFF) and WEBP_TYPE in data[:16]:
        return "webp"
    if _looks_like_heic(data):
        return "heic"
    if suffix in IMAGE_SUFFIXES:
        return "mismatch"
    return "unknown"


def _looks_like_qb(data: bytes, suffix: str) -> bool:
    if suffix in {".qb", ".qbt", ".qbcl"}:
        return True
    if len(data) >= 4:
        ver = int.from_bytes(data[:4], "little")
        if ver in {0x0100, 0x0101} and suffix in {".qb", ""}:
            return True
    return False


def _looks_like_heic(data: bytes) -> bool:
    if len(data) < 12:
        return False
    if data[4:8] != b"ftyp":
        return False
    brand = data[8:12].lower()
    return brand in {b"heic", b"heif", b"mif1", b"msf1"} or b"heic" in data[8:24].lower()


def _looks_like_obj(data: bytes) -> bool:
    try:
        head = data[:200].decode("utf-8", "ignore")
    except Exception:
        return False
    return bool(re.search(r"^(v |vn |vt |f )", head, re.M))


def _ext_matches(kind: str, filename: str) -> bool:
    suffix = Path(filename or "").suffix.lower()
    if not suffix:
        return True
    expect = {
        "png": {".png"},
        "jpeg": {".jpg", ".jpeg"},
        "webp": {".webp"},
        "heic": {".heic", ".heif"},
        "glb": {".glb", ".gltf"},
        "obj": {".obj"},
    }
    allowed = expect.get(kind)
    return allowed is None or suffix in allowed


def _materialize_files(files: list[IngestFile], *, job_id: str, canonical_dir: Path) -> list[Artifact]:
    artifacts: list[Artifact] = []
    seen: set[tuple[str, str]] = set()
    canonical_dir.mkdir(parents=True, exist_ok=True)
    for item in files:
        kind = _sniff(item.data, item.filename)
        if kind == "voxel":
            raise _Reject("COPYRIGHT_ASSET", "voxel binaries (.qb/.vox) are not accepted as input")
        if kind == "video":
            raise _Reject("VIDEO", "video / animated frames are not accepted")
        if kind in {"reject", "unknown", "mismatch"}:
            raise _Reject("UNSUPPORTED_TYPE", f"unsupported or mismatched type for {kind}")
        if not _ext_matches(kind, item.filename):
            raise _Reject("UNSUPPORTED_TYPE", "filename suffix does not match file magic")
        if kind in {"glb", "obj"}:
            if len(item.data) > MAX_MESH_BYTES:
                raise _Reject("TOO_LARGE", "mesh exceeds 20MB")
            sha = hashlib.sha256(item.data).hexdigest()
            key = (sha, item.slot or "")
            if key in seen:
                continue
            seen.add(key)
            path = canonical_dir / f"{sha}{'.glb' if kind == 'glb' else '.obj'}"
            path.write_bytes(item.data)
            artifacts.append(
                Artifact(
                    id="art_" + sha[:12],
                    role="mesh",
                    media="model/gltf-binary" if kind == "glb" else "model/obj",
                    sha256=sha,
                    uri=_uri(job_id, path.name),
                    source=SourceInfo(
                        provenance="user_upload",
                        slot=item.slot,
                        original_name_hash=hashlib.sha256((item.filename or "").encode()).hexdigest()[:16],
                    ),
                    bytes=len(item.data),
                    assignment=Assignment(confidence=1.0 if item.slot else 0.0, reason="hud_slot" if item.slot else "mesh"),
                )
            )
            continue
        if len(item.data) > MAX_IMAGE_BYTES:
            raise _Reject("TOO_LARGE", "image exceeds 8MB")
        art = _canonicalize_image(item, job_id=job_id, canonical_dir=canonical_dir)
        key = (art.sha256, art.source.slot or "")
        if key in seen:
            continue
        seen.add(key)
        artifacts.append(art)
    return artifacts


def _uri(job_id: str, name: str) -> str:
    return f"{job_id}/ingest/canonical/{name}"


def _canonicalize_image(item: IngestFile, *, job_id: str, canonical_dir: Path) -> Artifact:
    kind = _sniff(item.data, item.filename)
    try:
        im = _open_still(item.data, kind)
    except Image.DecompressionBombError as exc:
        raise _Reject("DECOMPRESSION_BOMB", "image exceeds 16MP") from exc
    except UnidentifiedImageError as exc:
        raise _Reject("UNSUPPORTED_TYPE", "cannot decode image") from exc
    except _Reject:
        raise
    except Exception as exc:
        raise _Reject("UNSUPPORTED_TYPE", f"cannot decode image: {exc}") from exc

    if max(im.size) > MAX_EDGE:
        raise _Reject("TOO_LARGE", f"long edge {max(im.size)} exceeds {MAX_EDGE}")
    if im.size[0] * im.size[1] > MAX_PIXELS:
        raise _Reject("DECOMPRESSION_BOMB", "image exceeds 16MP")

    im = ImageOps.exif_transpose(im)
    im = _to_srgb_rgba(im)
    arr = np.asarray(im)
    bg, white_risk, pix_art, perspective = _classify_background(arr)
    if max(im.size) >= 32 or pix_art:
        pass
    scaled = _scale_canonical(im, pixel_art=pix_art, sketch=False)
    png = _encode_png(scaled)
    sha = hashlib.sha256(png).hexdigest()
    path = canonical_dir / f"{sha}.png"
    path.write_bytes(png)

    slot = item.slot if item.slot in SLOT_ROLES else None
    role = SLOT_ROLES.get(slot or "", "photo")
    eligible = bool(slot) and bg in {"transparent", "near_white"} and perspective != "photo"
    if pix_art and slot:
        eligible = True
        perspective = "ortho_candidate"
    return Artifact(
        id="art_" + sha[:12],
        role=role,
        media="image/png",
        sha256=sha,
        uri=_uri(job_id, path.name),
        source=SourceInfo(
            provenance="user_upload",
            slot=slot,
            original_name_hash=hashlib.sha256((item.filename or "").encode()).hexdigest()[:16],
        ),
        image=ImageInfo(
            width=scaled.size[0],
            height=scaled.size[1],
            color_space="sRGB",
            alpha=True,
            bg_class=bg,
            white_subject_risk=white_risk,
            perspective_class=perspective,
            eligible_for_p1=eligible,
            pixel_art=pix_art,
        ),
        assignment=Assignment(confidence=1.0 if slot else 0.4, reason="hud_slot" if slot else "unlabeled"),
        bytes=len(png),
    )


def _open_still(data: bytes, kind: str) -> Image.Image:
    if kind == "heic":
        try:
            import pillow_heif  # type: ignore

            pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise _Reject("UNSUPPORTED_TYPE", "HEIC requires pillow-heif") from exc
    bio = io.BytesIO(data)
    im = Image.open(bio)
    n_frames = int(getattr(im, "n_frames", 1) or 1)
    if n_frames > 1:
        raise _Reject("VIDEO", "animated images are not accepted")
    im.load()
    return im


def _to_srgb_rgba(im: Image.Image) -> Image.Image:
    icc = im.info.get("icc_profile")
    if icc:
        try:
            from PIL import ImageCms

            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst = ImageCms.createProfile("sRGB")
            im = ImageCms.profileToProfile(im, src, dst, outputMode=im.mode if im.mode in {"RGB", "RGBA"} else "RGB")
        except Exception:
            pass
    if im.mode != "RGBA":
        im = im.convert("RGBA")
    # Drop metadata by copying pixels only.
    return Image.fromarray(np.asarray(im.convert("RGBA")))


def _classify_background(arr: np.ndarray) -> tuple[str, bool, bool, str]:
    a = arr[..., 3]
    r = arr[..., 0].astype(np.int16)
    g = arr[..., 1].astype(np.int16)
    b = arr[..., 2].astype(np.int16)
    trans = a < 16
    chroma = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    near_white = (r >= 245) & (g >= 245) & (b >= 245) & (chroma <= 10) & ~trans
    n = arr.shape[0] * arr.shape[1]
    trans_ratio = float(np.count_nonzero(trans)) / max(n, 1)
    white_ratio = float(np.count_nonzero(near_white)) / max(n, 1)
    colors = int(np.unique(arr.reshape(-1, 4), axis=0).shape[0])
    pix_art = max(arr.shape[0], arr.shape[1]) <= 256 and colors <= 64
    if trans_ratio >= 0.08:
        bg = "transparent"
    elif white_ratio >= 0.20:
        bg = "near_white"
    elif pix_art or colors <= 16:
        bg = "unknown"
    elif trans_ratio < 0.01 and white_ratio < 0.05 and colors > 64:
        bg = "busy"
    else:
        bg = "unknown"
    interior = ~trans
    interior_n = int(np.count_nonzero(interior))
    interior_white = 0.0
    if interior_n:
        interior_white = float(np.count_nonzero(near_white & interior)) / interior_n
    white_risk = bg == "near_white" and interior_white > 0.40
    h, w = arr.shape[:2]
    photo = (not pix_art) and max(h, w) > 64 and bg == "busy"
    perspective = (
        "photo"
        if photo
        else ("ortho_candidate" if pix_art or bg in {"transparent", "near_white"} else "unknown")
    )
    return bg, white_risk, pix_art, perspective


def _scale_canonical(im: Image.Image, *, pixel_art: bool, sketch: bool) -> Image.Image:
    w, h = im.size
    long_edge = max(w, h)
    if pixel_art or sketch:
        return im
    if long_edge <= CANON_LONG_EDGE:
        return im
    scale = CANON_LONG_EDGE / long_edge
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return im.resize((nw, nh), Image.Resampling.LANCZOS)


def _encode_png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _ortho_triple(artifacts: list[Artifact]) -> dict[str, Artifact] | None:
    found: dict[str, Artifact] = {}
    for art in artifacts:
        slot = art.source.slot
        if slot in SLOT_ROLES:
            found[slot] = art
    if set(found) == {"front", "side", "top"}:
        return found
    return None


def _axis_ok(triple: dict[str, Artifact]) -> bool:
    f = triple["front"].image
    s = triple["side"].image
    t = triple["top"].image
    if not (f and s and t):
        return False
    def rel(a: int, b: int) -> float:
        return abs(a - b) / max(a, b, 1)
    return rel(f.width, t.width) <= 0.05 and rel(f.height, s.height) <= 0.05 and rel(s.width, t.height) <= 0.05


def _apply_size_from_views(intent: Intent, artifacts: list[Artifact], route: str) -> None:
    if intent.size_source == "user":
        return
    if route != "p1_ortho":
        return
    triple = _ortho_triple(artifacts)
    if not triple:
        return
    f, s, t = triple["front"].image, triple["side"].image, triple["top"].image
    if not (f and s and t):
        return
    if f.pixel_art and s.pixel_art and t.pixel_art and _axis_ok(triple):
        size = (f.width, f.height, s.width)
        if max(size) <= 64:
            intent.size = size
            intent.size_source = "pixel_art"


def _route(
    intent: Intent,
    artifacts: list[Artifact],
    *,
    building_ask: bool,
) -> tuple[str, str, list[Question], list[str], Rejection | None]:
    flags: list[str] = []
    questions: list[Question] = []
    images = [a for a in artifacts if a.image is not None]
    meshes = [a for a in artifacts if a.role == "mesh"]

    if building_ask:
        questions.append(
            Question(
                id="shaped_building",
                text="这看起来像建筑外形。确认这是一件独立道具（例如音乐盒），而不是房屋/室内吗？",
            )
        )
        return "needs_user", "research_then_concept", questions, flags, None

    if meshes and not images:
        return "deferred", "mesh_later", [], flags, None

    for art in images:
        if art.image and art.image.white_subject_risk:
            flags.append("white_subject_risk")
        if art.image and max(art.image.width, art.image.height) < 32 and not art.image.pixel_art:
            flags.append("tiny")

    unlabeled = [a for a in images if a.source.slot not in SLOT_ROLES]
    triple = _ortho_triple(images)

    if triple:
        busy = [
            slot
            for slot, art in triple.items()
            if art.image and (art.image.bg_class == "busy" or art.image.perspective_class == "photo")
        ]
        if busy:
            questions.append(
                Question(
                    id="ortho_slot_photo",
                    text="正交槽里的图更像透视照片或复杂背景。要先做成正交正/侧/顶再开炉吗？",
                )
            )
            for art in triple.values():
                if art.image:
                    art.image.eligible_for_p1 = False
            return "needs_user", "concept_then_p1", questions, flags, None
        if not _axis_ok(triple):
            questions.append(
                Question(
                    id="axis_mismatch",
                    text="三张正交图的宽高对不齐（正视宽应等于顶视宽，正视高应等于侧视高）。请重新对齐后再开炉。",
                )
            )
            return "needs_user", "p1_ortho", questions, flags, None
        if "white_subject_risk" in flags:
            questions.append(
                Question(
                    id="white_subject",
                    text="浅色主体可能被当成白底抠掉。要保留浅色，还是按透明底处理？",
                )
            )
            return "needs_user", "p1_ortho", questions, flags, None
        for art in triple.values():
            if art.image:
                art.image.eligible_for_p1 = True
                art.image.perspective_class = "ortho_candidate"
        return "ready", "p1_ortho", [], flags, None

    if len(images) == 0:
        if not intent.prompt:
            questions.append(Question(id="empty", text="请描述要做的独立道具 / 物品 / 植物 / 动物。"))
            return "needs_user", "research_then_concept", questions, flags, None
        return "ready", "research_then_concept", [], flags, None

    if len(images) == 1:
        art = images[0]
        if art.image:
            art.image.eligible_for_p1 = False
            art.role = "concept" if art.role == "photo" else art.role
        return "ready", "concept_then_p1", [], flags, None

    if 2 <= len(unlabeled) <= 6:
        questions.append(
            Question(
                id="which_views",
                text="哪张是正视、右侧视、顶视？文件名不能单独决定槽位。",
            )
        )
        return "needs_user", "concept_then_p1", questions, flags, None

    questions.append(Question(id="which_views", text="请指定正/侧/顶三张正交图，或只留一张概念图。"))
    return "needs_user", "concept_then_p1", questions, flags, None
