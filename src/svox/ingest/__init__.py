"""S1 ingest: files + text → InputBundle. No model calls."""

from __future__ import annotations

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
from svox.ingest.pipeline import ingest

__all__ = [
    "SCHEMA",
    "Artifact",
    "Assignment",
    "ImageInfo",
    "IngestFile",
    "InputBundle",
    "Intent",
    "Question",
    "Rejection",
    "SourceInfo",
    "ingest",
]
