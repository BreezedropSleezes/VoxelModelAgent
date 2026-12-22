"""Local / LAN SDXL + LoRA painter HTTP microservice for HearthVox S2.

Zero extra web framework dependencies (uses stdlib ThreadingHTTPServer).
Serializes concurrent S2 requests (4-way batch) via a global inference lock so a
single GPU (e.g. RTX 4080 Super 16GB) never OOMs.

Endpoints:
  GET  /health   -> {"ok": true, "model": "...", "device": "...", "lora": "..."}
  POST /v1/paint -> {"png_base64": "...", "model_id": "...", "seed": 42, "elapsed_ms": 2800}

Usage (on RTX 4080 Super LAN host):
  python scripts/local_painter_server.py \
      --host 0.0.0.0 --port 8788 \
      --base-model stabilityai/stable-diffusion-xl-base-1.0 \
      --lora out/lora-weights/svox_style_sdxl_v1.safetensors

Smoke-test on any machine without GPU/weights:
  python scripts/local_painter_server.py --mock --port 8788
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class PainterEngine:
    def __init__(
        self,
        *,
        base_model: str,
        lora_path: Path | None,
        model_id: str,
        dtype_name: str = "bf16",
        cpu_offload: bool = False,
        mock: bool = False,
    ) -> None:
        self.base_model = base_model
        self.lora_path = lora_path
        self.model_id = model_id
        self.mock = mock
        self.device = "mock"
        self.pipe: Any = None
        self._lock = threading.Lock()

        if not mock:
            self._load_pipeline(dtype_name=dtype_name, cpu_offload=cpu_offload)

    def _load_pipeline(self, *, dtype_name: str, cpu_offload: bool) -> None:
        import torch
        from diffusers import DPMSolverMultistepScheduler, StableDiffusionXLPipeline

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available; pass --mock for dry-run testing.")

        dtype = torch.bfloat16 if dtype_name == "bf16" else torch.float16
        print(f"[local_painter] loading base model: {self.base_model} ({dtype_name})...", flush=True)
        pipe = StableDiffusionXLPipeline.from_pretrained(
            self.base_model,
            torch_dtype=dtype,
            use_safetensors=True,
        )
        pipe.scheduler = DPMSolverMultistepScheduler.from_config(
            pipe.scheduler.config,
            use_karras_sigmas=True,
        )
        if self.lora_path is not None:
            if not self.lora_path.is_file():
                raise FileNotFoundError(f"LoRA weights not found: {self.lora_path}")
            print(f"[local_painter] loading LoRA: {self.lora_path}...", flush=True)
            pipe.load_lora_weights(str(self.lora_path.parent), weight_name=self.lora_path.name)

        if cpu_offload:
            pipe.enable_model_cpu_offload()
            pipe.enable_vae_tiling()
            self.device = "cuda:cpu_offload"
        else:
            pipe = pipe.to("cuda")
            self.device = "cuda"

        self.pipe = pipe
        print(f"[local_painter] ready on {self.device}.", flush=True)

    def paint(
        self,
        *,
        prompt: str,
        negative_prompt: str = "",
        seed: int = 42,
        width: int = 1024,
        height: int = 1024,
        steps: int = 24,
        guidance_scale: float = 7.0,
        lora_scale: float = 0.85,
    ) -> tuple[bytes, int]:
        started = time.time()
        with self._lock:
            if self.mock:
                from svox.concept.paint import mock_concept_png

                png = mock_concept_png(seed, subject=prompt)
                return png, int((time.time() - started) * 1000)

            import torch

            gen_device = "cuda" if self.device == "cuda" else "cpu"
            generator = torch.Generator(device=gen_device).manual_seed(int(seed) & 0xFFFFFFFF)
            kwargs: dict[str, Any] = {
                "prompt": prompt,
                "negative_prompt": negative_prompt or None,
                "num_inference_steps": max(4, min(60, int(steps))),
                "guidance_scale": float(guidance_scale),
                "width": max(512, min(1536, int(width))),
                "height": max(512, min(1536, int(height))),
                "generator": generator,
            }
            if self.lora_path is not None:
                kwargs["cross_attention_kwargs"] = {"scale": float(lora_scale)}

            with torch.inference_mode():
                image = self.pipe(**kwargs).images[0]

            buf = io.BytesIO()
            image.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), int((time.time() - started) * 1000)


def make_handler(engine: PainterEngine) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "model": engine.model_id,
                        "base_model": engine.base_model,
                        "lora": str(engine.lora_path.name) if engine.lora_path else None,
                        "device": engine.device,
                        "mock": engine.mock,
                    },
                )
                return
            self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.rstrip("/") != "/v1/paint":
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if not isinstance(body, dict) or not body.get("prompt"):
                    self._send_json(400, {"ok": False, "error": "prompt is required"})
                    return
                seed = int(body.get("seed") or 42)
                png, elapsed_ms = engine.paint(
                    prompt=str(body["prompt"]),
                    negative_prompt=str(body.get("negative_prompt") or ""),
                    seed=seed,
                    width=int(body.get("width") or 1024),
                    height=int(body.get("height") or 1024),
                    steps=int(body.get("steps") or 24),
                    guidance_scale=float(body.get("guidance_scale") or 7.0),
                    lora_scale=float(body.get("lora_scale") if body.get("lora_scale") is not None else 0.85),
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "png_base64": base64.b64encode(png).decode("ascii"),
                        "model_id": engine.model_id,
                        "seed": seed,
                        "elapsed_ms": elapsed_ms,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                self._send_json(500, {"ok": False, "error": str(exc)})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"[local_painter] {self.address_string()} - {fmt % args}", flush=True)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="HearthVox local/LAN SDXL LoRA painter microservice.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (0.0.0.0 allows LAN access)")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--base-model", default="stabilityai/stable-diffusion-xl-base-1.0")
    parser.add_argument("--lora", type=Path, default=None, help="Path to LoRA .safetensors")
    parser.add_argument("--model-id", default="sdxl-svox-lora-v1")
    parser.add_argument("--dtype", choices=("bf16", "fp16"), default="bf16")
    parser.add_argument("--cpu-offload", action="store_true", help="Enable CPU offload for <=8GB VRAM")
    parser.add_argument("--mock", action="store_true", help="Serve mock PNGs without loading SDXL")
    args = parser.parse_args()

    engine = PainterEngine(
        base_model=args.base_model,
        lora_path=args.lora,
        model_id=args.model_id,
        dtype_name=args.dtype,
        cpu_offload=args.cpu_offload,
        mock=args.mock,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    print(f"[local_painter] listening on http://{args.host}:{args.port} (model={args.model_id})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[local_painter] shutting down.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
