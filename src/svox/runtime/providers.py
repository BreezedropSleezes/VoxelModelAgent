"""Provider protocols, mock implementations, and the Runtime facade.

Prod adapters: OpenAI / Recraft / Brave HTTP in W4. fal mesh stays stub until W5.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from svox.runtime.config import RoleConfig, RuntimeConfig, load_runtime_config, repo_root
from svox.runtime.log import RunLog, hash_payload


class MissingSecretError(RuntimeError):
    """Prod mode needs an env secret that is not set."""


class UnknownRoleError(KeyError):
    pass


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatRequest:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    script: list[dict[str, Any]] | None = None
    images: list[bytes] | None = None


@dataclass
class ChatResponse:
    text: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class ImageGenRequest:
    prompt: str
    seed: int = 42
    size: str = "1024x1024"
    n: int = 1
    colors: list[tuple[int, int, int]] | None = None
    background: tuple[int, int, int] | None = None
    negative_prompt: str | None = None
    subject: str | None = None


@dataclass
class ImageGenResult:
    png: bytes
    seed: int
    model_id: str


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str
    domain: str
    image_url: str | None = None


@dataclass
class Mesh3DRequest:
    image_png: bytes
    seed: int = 42


@dataclass
class Mesh3DResult:
    glb: bytes | None
    view_pngs: dict[str, bytes]
    model_id: str


class ChatProvider(Protocol):
    def complete(self, role: RoleConfig, request: ChatRequest) -> ChatResponse: ...


class ImageProvider(Protocol):
    def generate(self, role: RoleConfig, request: ImageGenRequest) -> ImageGenResult: ...


class SearchProvider(Protocol):
    def search(self, role: RoleConfig, query: str, k: int = 6) -> list[SearchResult]: ...


class Mesh3DProvider(Protocol):
    def generate(self, role: RoleConfig, request: Mesh3DRequest) -> Mesh3DResult: ...


class SegmentProvider(Protocol):
    def segment(self, role: RoleConfig, png: bytes) -> bytes: ...


def _read_box_png(name: str) -> bytes:
    path = repo_root() / "refs" / "examples" / "box" / name
    return path.read_bytes()


class MockChatProvider:
    def complete(self, role: RoleConfig, request: ChatRequest) -> ChatResponse:
        del role
        script = request.script
        if not script:
            return ChatResponse(text="mock-idle", tool_calls=[])
        step = script[0]
        kind = step.get("type") or ("tool" if step.get("name") else "text")
        if kind == "tool":
            return ChatResponse(
                tool_calls=[
                    ToolCall(name=str(step.get("name")), arguments=dict(step.get("arguments") or {}))
                ]
            )
        return ChatResponse(text=str(step.get("text") or ""))


class MockImageProvider:
    def generate(self, role: RoleConfig, request: ImageGenRequest) -> ImageGenResult:
        return ImageGenResult(png=_read_box_png("front.png"), seed=request.seed, model_id=role.model)


class MockSearchProvider:
    def search(self, role: RoleConfig, query: str, k: int = 6) -> list[SearchResult]:
        del role, query, k
        return []


class MockMesh3DProvider:
    def __init__(self) -> None:
        self.calls = 0

    def generate(self, role: RoleConfig, request: Mesh3DRequest) -> Mesh3DResult:
        del request
        self.calls += 1
        return Mesh3DResult(
            glb=None,
            view_pngs={
                "front": _read_box_png("front.png"),
                "side": _read_box_png("side.png"),
                "top": _read_box_png("top.png"),
            },
            model_id=role.model,
        )


class MockSegmentProvider:
    def segment(self, role: RoleConfig, png: bytes) -> bytes:
        del role
        return png


class ProdStub:
    """W0: refuse to call the network; demand secrets."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def complete(self, role: RoleConfig, request: ChatRequest) -> ChatResponse:
        del request
        raise RuntimeError(f"prod {self.kind} HTTP is not wired yet (role={role.name})")

    def generate(self, role: RoleConfig, request: Any) -> Any:
        del request
        raise RuntimeError(f"prod {self.kind} HTTP is not wired yet (role={role.name})")

    def search(self, role: RoleConfig, query: str, k: int = 6) -> list[SearchResult]:
        del query, k
        raise RuntimeError(f"prod {self.kind} HTTP is not wired yet (role={role.name})")


class Runtime:
    def __init__(self, config: RuntimeConfig) -> None:
        self.config = config
        self.log = RunLog()
        if config.mode == "mock":
            self._chat: ChatProvider = MockChatProvider()
            self._image: ImageProvider = MockImageProvider()
            self._search: SearchProvider = MockSearchProvider()
            self._mesh: Mesh3DProvider = MockMesh3DProvider()
            self._segment: SegmentProvider = MockSegmentProvider()
        else:
            from svox.runtime.http import (
                BraveSearchProvider,
                FalMesh3DProvider,
                FalSegmentProvider,
                OpenAIChatProvider,
                ProdImageProvider,
            )

            self._chat = OpenAIChatProvider()
            self._image = ProdImageProvider()
            self._search = BraveSearchProvider()
            self._mesh = FalMesh3DProvider()
            self._segment = FalSegmentProvider()

    def role(self, name: str) -> RoleConfig:
        try:
            return self.config.roles[name]
        except KeyError as exc:
            raise UnknownRoleError(name) from exc

    def require_secret(self, role: RoleConfig) -> None:
        if self.config.mode != "prod":
            return
        if role.optional or not role.secret:
            return
        if not os.environ.get(role.secret):
            raise MissingSecretError(
                f"role {role.name} needs environment variable {role.secret} "
                f"(HEARTHVOX_MODELS={self.config.mode})"
            )

    def chat(self, role_name: str, request: ChatRequest) -> ChatResponse:
        role = self.role(role_name)
        self.require_secret(role)
        started = time.time()
        digest = hash_payload([role.model, repr(request.messages)])
        try:
            response = self._chat.complete(role, request)
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=True,
                input_hash=digest,
            )
            return response
        except Exception as exc:
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=False,
                input_hash=digest,
                error=str(exc),
            )
            raise

    def paint(self, role_name: str, request: ImageGenRequest) -> ImageGenResult:
        role = self.role(role_name)
        self.require_secret(role)
        started = time.time()
        digest = hash_payload([role.model, request.prompt, str(request.seed)])
        try:
            result = self._image.generate(role, request)
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=result.model_id,
                started=started,
                ok=True,
                input_hash=digest,
                extra={"seed": request.seed},
            )
            return result
        except Exception as exc:
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=False,
                input_hash=digest,
                error=str(exc),
            )
            raise

    def search(self, query: str, k: int = 6) -> list[SearchResult]:
        role = self.role("search")
        self.require_secret(role)
        started = time.time()
        digest = hash_payload([query, str(k)])
        try:
            results = self._search.search(role, query, k)
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model or "brave",
                started=started,
                ok=True,
                input_hash=digest,
                extra={"n": len(results)},
            )
            return results
        except Exception as exc:
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model or "brave",
                started=started,
                ok=False,
                input_hash=digest,
                error=str(exc),
            )
            raise

    def segment(self, role_name: str, png: bytes) -> bytes:
        role = self.role(role_name)
        self.require_secret(role)
        started = time.time()
        digest = hash_payload([role.model, png[:64]])
        try:
            out = self._segment.segment(role, png)
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=True,
                input_hash=digest,
            )
            return out
        except Exception as exc:
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=False,
                input_hash=digest,
                error=str(exc),
            )
            raise

    def mesh(self, role_name: str, request: Mesh3DRequest) -> Mesh3DResult:
        role = self.role(role_name)
        self.require_secret(role)
        started = time.time()
        digest = hash_payload([role.model, request.image_png[:64], str(request.seed)])
        try:
            result = self._mesh.generate(role, request)
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=result.model_id,
                started=started,
                ok=True,
                input_hash=digest,
            )
            return result
        except Exception as exc:
            self.log.record(
                role=role.name,
                provider=role.provider,
                model_id=role.model,
                started=started,
                ok=False,
                input_hash=digest,
                error=str(exc),
            )
            raise


def load_runtime(path: str | Path | None = None, *, mode: str | None = None) -> Runtime:
    return Runtime(load_runtime_config(path, mode=mode))
