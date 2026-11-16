"""In-memory ephemeral research images. Never written under the job tree."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any


TTL_S = 15 * 60


@dataclass
class EphemeralImage:
    eid: str
    sha256: str
    png: bytes
    url: str
    width: int
    height: int
    expires_at: float


class EphemeralStore:
    def __init__(self) -> None:
        self._items: dict[str, EphemeralImage] = {}

    def put(self, png: bytes, url: str, width: int, height: int) -> EphemeralImage:
        sha = hashlib.sha256(png).hexdigest()
        eid = "eph_" + sha[:12]
        item = EphemeralImage(
            eid=eid,
            sha256=sha,
            png=png,
            url=url,
            width=width,
            height=height,
            expires_at=time.time() + TTL_S,
        )
        self._items[eid] = item
        return item

    def get(self, eid: str) -> EphemeralImage | None:
        item = self._items.get(eid)
        if item is None:
            return None
        if time.time() > item.expires_at:
            self._items.pop(eid, None)
            return None
        return item

    def clear(self) -> None:
        self._items.clear()

    def snapshot_refs(self) -> list[dict[str, Any]]:
        return [
            {"role": "material", "url": it.url, "sha256": it.sha256, "retained": False}
            for it in self._items.values()
        ]
