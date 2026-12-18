"""Load pinned role config. Model ids live here; secrets do not."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

KNOWN_ROLES = frozenset(
    {
        "planner",
        "vision",
        "painter",
        "painter_flat",
        "painter_fast",
        "search",
        "segment",
        "ortho_mesh",
        "ortho_mesh_fb",
        "identity",
    }
)


@dataclass(frozen=True)
class RoleConfig:
    name: str
    provider: str
    model: str
    timeout_s: float
    secret: str | None
    optional: bool = False
    extra: dict[str, Any] | None = None


@dataclass(frozen=True)
class RuntimeConfig:
    path: Path
    mode: str
    roles: dict[str, RoleConfig]


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return Path.cwd()


def default_config_path() -> Path:
    root = repo_root()
    profile = (os.environ.get("HEARTHVOX_MODELS_PROFILE") or "").strip().lower()
    if profile and profile != "default":
        for relative in (f"configs/models.{profile}.yaml", f"config/models.{profile}.yaml"):
            path = root / relative
            if path.is_file():
                return path
        raise FileNotFoundError(f"models.{profile}.yaml not found under configs/ or config/")
    for relative in ("configs/models.yaml", "config/models.yaml"):
        path = root / relative
        if path.is_file():
            return path
    raise FileNotFoundError("models.yaml not found under configs/ or config/")


def load_runtime_config(path: str | Path | None = None, *, mode: str | None = None) -> RuntimeConfig:
    cfg_path = Path(path) if path else Path(os.environ.get("HEARTHVOX_MODELS_CONFIG") or default_config_path())
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"models config must be a mapping: {cfg_path}")

    resolved_mode = (mode or os.environ.get("HEARTHVOX_MODELS") or raw.get("mode_default") or "mock").lower()
    if resolved_mode not in {"mock", "prod"}:
        raise ValueError(f"HEARTHVOX_MODELS must be mock|prod, got {resolved_mode}")

    roles_raw = raw.get("roles") or {}
    roles: dict[str, RoleConfig] = {}
    unknown = set(roles_raw) - KNOWN_ROLES
    if unknown:
        raise ValueError(f"unknown model roles in {cfg_path}: {sorted(unknown)}")
    missing = KNOWN_ROLES - set(roles_raw)
    if missing:
        raise ValueError(f"models.yaml missing roles: {sorted(missing)}")

    for name, block in roles_raw.items():
        if not isinstance(block, dict):
            raise ValueError(f"role {name} must be a mapping")
        extra = {
            k: v
            for k, v in block.items()
            if k not in {"provider", "model", "timeout_s", "secret", "optional"}
        }
        roles[name] = RoleConfig(
            name=name,
            provider=str(block.get("provider") or ""),
            model=str(block.get("model") or ""),
            timeout_s=float(block.get("timeout_s") or 30),
            secret=block.get("secret"),
            optional=bool(block.get("optional", False)),
            extra=extra or None,
        )
    return RuntimeConfig(path=cfg_path, mode=resolved_mode, roles=roles)
