"""Outer workshop FSM. Not an LLM loop. Persist `fsm.json` per job."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from svox.runtime import MissingSecretError, Runtime

SCHEMA = "svox.fsm.v1"

STATES = frozenset(
    {
        "ingest",
        "gate_a",
        "s2",
        "gate_b",
        "s3",
        "gate_c",
        "s4",
        "gate_d",
        "blocked",
        "rejected",
        "done",
    }
)

STAGE_ROLES = {
    "s2": ("planner", "painter"),
    "s3": ("ortho_mesh",),
    "revise": ("planner",),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_fsm(job_id: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "job_id": job_id,
        "state": "ingest",
        "missing": [],
        "stop_at": None,
        "confirmed_c": False,
        "revision": None,
        "event": "init",
        "s2_retries": 0,
        "s3_retries": 0,
        "updated_at": _now(),
        "history": [],
    }


def fsm_path(jobs_root: Path, job_id: str) -> Path:
    return Path(jobs_root) / job_id / "fsm.json"


def load_fsm(jobs_root: Path, job_id: str) -> dict[str, Any] | None:
    path = fsm_path(jobs_root, job_id)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def save_fsm(jobs_root: Path, job_id: str, fsm: dict[str, Any]) -> None:
    path = fsm_path(jobs_root, job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fsm, ensure_ascii=False, indent=2), encoding="utf-8")


def public_fsm(fsm: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": fsm.get("state"),
        "missing": list(fsm.get("missing") or []),
        "stop_at": fsm.get("stop_at"),
        "confirmed_c": bool(fsm.get("confirmed_c")),
        "revision": fsm.get("revision"),
        "event": fsm.get("event"),
    }


def transition(fsm: dict[str, Any], to: str, event: str) -> dict[str, Any]:
    if to not in STATES:
        raise ValueError(f"unknown fsm state: {to}")
    prev = fsm.get("state")
    now = _now()
    fsm["state"] = to
    fsm["event"] = event
    fsm["updated_at"] = now
    hist = list(fsm.get("history") or [])
    hist.append({"at": now, "from": prev, "to": to, "event": event})
    fsm["history"] = hist[-40:]
    return fsm


def missing_secrets(runtime: Runtime, stage: str) -> list[str]:
    """Named env keys the current mode still needs. Mock never missing."""
    if runtime.config.mode != "prod":
        return []
    roles = STAGE_ROLES.get(stage) or ()
    found: list[str] = []
    seen: set[str] = set()
    for name in roles:
        role = runtime.role(name)
        try:
            runtime.require_secret(role)
        except MissingSecretError:
            secret = role.secret
            if secret and secret not in seen:
                seen.add(secret)
                found.append(secret)
    return found


def apply_fsm(
    jobs_root: Path,
    job_id: str,
    payload: dict[str, Any],
    *,
    state: str | None = None,
    event: str = "",
    missing: list[str] | None = None,
    stop_at: str | None = None,
    confirmed_c: bool | None = None,
    revision: dict[str, Any] | None = None,
    block: bool = True,
) -> dict[str, Any]:
    fsm = load_fsm(jobs_root, job_id) or new_fsm(job_id)
    if confirmed_c is not None:
        fsm["confirmed_c"] = bool(confirmed_c)
    if revision is not None:
        fsm["revision"] = revision
    keys = list(missing or [])
    if keys:
        fsm["missing"] = keys
        fsm["stop_at"] = stop_at
        if block:
            transition(fsm, "blocked", event or "blocked")
        elif state:
            transition(fsm, state, event)
    else:
        fsm["missing"] = []
        if stop_at is not None:
            fsm["stop_at"] = stop_at
        if state:
            transition(fsm, state, event)
    save_fsm(jobs_root, job_id, fsm)
    payload["fsm"] = public_fsm(fsm)
    payload["id"] = job_id
    if keys:
        payload.setdefault("missing", keys)
    return payload
