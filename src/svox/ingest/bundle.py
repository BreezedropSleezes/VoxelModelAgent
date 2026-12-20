"""InputBundle dataclasses. Filenames never belong in model-facing fields."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


SCHEMA = "hearthvox.input_bundle/v1"

ROUTES = frozenset(
    {
        "p1_ortho",
        "concept_then_p1",
        "research_then_concept",
        "mesh_later",
        "rejected",
    }
)
STATUSES = frozenset({"ready", "needs_user", "rejected", "deferred"})


@dataclass
class IngestFile:
    data: bytes
    filename: str = "upload.bin"
    content_type: str = ""
    slot: str | None = None  # front | side | top | None

    @classmethod
    def from_path(cls, path: str | Path, *, slot: str | None = None) -> "IngestFile":
        p = Path(path)
        return cls(data=p.read_bytes(), filename=p.name, slot=slot)


@dataclass
class SourceInfo:
    provenance: str = "user_upload"
    slot: str | None = None
    original_name_hash: str | None = None


@dataclass
class ImageInfo:
    width: int
    height: int
    color_space: str = "sRGB"
    alpha: bool = True
    bg_class: str = "unknown"
    white_subject_risk: bool = False
    perspective_class: str = "unknown"
    eligible_for_p1: bool = False
    pixel_art: bool = False


@dataclass
class Assignment:
    confidence: float
    reason: str


@dataclass
class Artifact:
    id: str
    role: str
    media: str
    sha256: str
    uri: str
    source: SourceInfo
    image: ImageInfo | None = None
    assignment: Assignment | None = None
    bytes: int = 0


@dataclass
class Intent:
    prompt: str
    negative: str = ""
    category_hint: str = "unknown"
    size: tuple[int, int, int] = (16, 16, 16)
    size_source: str = "category_default"
    seed: int = 42
    palette_mode: str = "extract"
    palette: list[tuple[int, int, int]] = field(default_factory=list)
    occupancy_policy: str = "kernel_p1"


@dataclass
class Question:
    id: str
    text: str
    blocking: bool = True


@dataclass
class Rejection:
    code: str
    message: str


@dataclass
class InputBundle:
    schema: str
    bundle_id: str
    job_id: str
    created_at: str
    intent: Intent
    artifacts: list[Artifact]
    status: str
    route: str
    questions: list[Question] = field(default_factory=list)
    quality_flags: list[str] = field(default_factory=list)
    rejection: Rejection | None = None
    injection_flag: bool = False

    def to_dict(self) -> dict[str, Any]:
        def conv(obj: Any) -> Any:
            if isinstance(obj, tuple):
                return list(obj)
            if isinstance(obj, list):
                return [conv(x) for x in obj]
            if hasattr(obj, "__dataclass_fields__"):
                return {k: conv(v) for k, v in asdict(obj).items()}
            return obj

        data = {
            "schema": self.schema,
            "bundle_id": self.bundle_id,
            "job_id": self.job_id,
            "created_at": self.created_at,
            "intent": {
                "prompt": self.intent.prompt,
                "negative": self.intent.negative,
                "category_hint": self.intent.category_hint,
                "size": list(self.intent.size),
                "size_source": self.intent.size_source,
                "seed": self.intent.seed,
                "palette": {
                    "mode": self.intent.palette_mode,
                    "colors": [list(c) for c in self.intent.palette],
                },
                "occupancy_policy": self.intent.occupancy_policy,
            },
            "artifacts": [],
            "status": self.status,
            "route": self.route,
            "questions": [asdict(q) for q in self.questions],
            "quality_flags": list(self.quality_flags),
            "rejection": asdict(self.rejection) if self.rejection else None,
            "injection_flag": self.injection_flag,
        }
        for art in self.artifacts:
            block = {
                "id": art.id,
                "role": art.role,
                "media": art.media,
                "sha256": art.sha256,
                "uri": art.uri,
                "bytes": art.bytes,
                "source": asdict(art.source),
                "image": asdict(art.image) if art.image else None,
                "assignment": asdict(art.assignment) if art.assignment else None,
            }
            data["artifacts"].append(block)
        return data

    def write(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return path
