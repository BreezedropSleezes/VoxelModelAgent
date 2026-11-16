"""Append-only model call records (no secrets)."""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class CallRecord:
    at: float
    role: str
    provider: str
    model_id: str
    latency_ms: float
    ok: bool
    input_hash: str
    http_status: int | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def hash_payload(parts: list[bytes | str]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        raw = part.encode("utf-8") if isinstance(part, str) else part
        digest.update(len(raw).to_bytes(4, "big"))
        digest.update(raw)
    return digest.hexdigest()


class RunLog:
    def __init__(self) -> None:
        self.entries: list[CallRecord] = []

    def add(self, record: CallRecord) -> CallRecord:
        self.entries.append(record)
        return record

    def record(
        self,
        *,
        role: str,
        provider: str,
        model_id: str,
        started: float,
        ok: bool,
        input_hash: str,
        http_status: int | None = None,
        error: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> CallRecord:
        return self.add(
            CallRecord(
                at=started,
                role=role,
                provider=provider,
                model_id=model_id,
                latency_ms=(time.time() - started) * 1000.0,
                ok=ok,
                input_hash=input_hash,
                http_status=http_status,
                error=error,
                extra=extra or {},
            )
        )
