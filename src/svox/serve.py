"""Local workshop HTTP server: static HUD + ingest / S2 / Gate C / generate."""

from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from svox.runtime import load_runtime
from svox.runtime.settings import (
    apply_saved_settings_to_env,
    check_connectivity,
    public_config,
    save_settings,
)
from svox.workshop import (
    decode_payload,
    handle_forge,
    handle_gate_c,
    handle_ingest,
    handle_s2_pick,
    handle_s2_run,
    handle_s3_run,
    handle_turn,
    is_forbidden_job_path,
    parse_multipart,
)

MAX_BODY = 32 * 1024 * 1024


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in (here.parents[2], Path.cwd()):
        if (candidate / "web-preview").is_dir():
            return candidate
    return Path.cwd()


def decode_image_payload(payload: str) -> bytes:
    return decode_payload(payload)


def make_handler(*, web_root: Path, jobs_root: Path, examples_root: Path) -> type[BaseHTTPRequestHandler]:
    web_root = web_root.resolve()
    jobs_root = jobs_root.resolve()
    examples_root = examples_root.resolve()
    jobs_root.mkdir(parents=True, exist_ok=True)
    apply_saved_settings_to_env(jobs_root, overwrite=False)
    state = {"runtime": load_runtime()}

    class WorkshopHandler(BaseHTTPRequestHandler):
        server_version = "svox-workshop/0.1"

        def log_message(self, fmt: str, *args: object) -> None:
            sys_stderr = __import__("sys").stderr
            sys_stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            if path in {"/", "/index.html"}:
                self._send_file(web_root / "index.html")
                return
            if path == "/api/health":
                self._send_json(
                    {"ok": True, "service": "hearthvox", "ingest": True, "s2": True, "s3": True, "fsm": True}
                )
                return
            if path == "/api/config":
                self._send_json(public_config(jobs_root))
                return
            if path.startswith("/jobs/"):
                rel = path[len("/jobs/") :]
                if is_forbidden_job_path(rel):
                    self._send_json({"ok": False, "error": "not found"}, 404)
                    return
                self._send_under(jobs_root, rel)
                return
            if path.startswith("/examples/"):
                rel = path[len("/examples/") :]
                self._send_under(examples_root, rel)
                return
            rel = path.lstrip("/")
            self._send_under(web_root, rel)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            try:
                if parsed.path == "/api/ingest":
                    result = self._ingest()
                    self._send_json(result, 200)
                    return
                if parsed.path == "/api/gate":
                    payload = self._read_body_as_json()
                    result = handle_gate_c(jobs_root=jobs_root, job_id=str(payload.get("id") or ""))
                    self._send_json(result, 200)
                    return
                if parsed.path == "/api/generate":
                    payload = self._read_body_as_json()
                    if payload.get("front") or payload.get("side") or payload.get("top"):
                        raise ValueError("开炉不再直接吃槽位图，请先收件并确认三视（过门 C）")
                    res_val = payload.get("resolution")
                    res_int = int(res_val) if res_val not in (None, "") else None
                    result = handle_forge(
                        jobs_root=jobs_root,
                        job_id=str(payload.get("id") or ""),
                        resolution=res_int,
                    )
                    self._send_json(result, 200 if result.get("ok") else 400)
                    return
                if parsed.path in {"/api/s2/run", "/api/s2"}:
                    payload = self._read_body_as_json()
                    result = handle_s2_run(
                        jobs_root=jobs_root,
                        job_id=str(payload.get("id") or ""),
                        runtime=state["runtime"],
                    )
                    self._send_json(result, 200 if result.get("ok") else 400)
                    return
                if parsed.path == "/api/s2/pick":
                    payload = self._read_body_as_json()
                    result = handle_s2_pick(
                        jobs_root=jobs_root,
                        job_id=str(payload.get("id") or ""),
                        pick_id=str(payload.get("pick_id") or payload.get("id_pick") or ""),
                    )
                    self._send_json(result, 200 if result.get("ok") else 400)
                    return
                if parsed.path in {"/api/s3/run", "/api/s3"}:
                    payload = self._read_body_as_json()
                    result = handle_s3_run(
                        jobs_root=jobs_root,
                        job_id=str(payload.get("id") or ""),
                        runtime=state["runtime"],
                    )
                    self._send_json(result, 200 if result.get("ok") else 400)
                    return
                if parsed.path == "/api/turn":
                    payload = self._read_body_as_json()
                    result = handle_turn(jobs_root=jobs_root, payload=payload, runtime=state["runtime"])
                    self._send_json(result, 200 if result.get("ok") else 400)
                    return
                if parsed.path == "/api/config":
                    payload = self._read_body_as_json()
                    save_settings(jobs_root, payload)
                    state["runtime"] = load_runtime()
                    self._send_json(public_config(jobs_root), 200)
                    return
                if parsed.path == "/api/config/check":
                    result = check_connectivity(jobs_root)
                    self._send_json(result, 200)
                    return
                self._send_json({"ok": False, "error": "unknown endpoint"}, 404)
            except Exception as exc:  # noqa: BLE001 — surface to the HUD
                self._send_json({"ok": False, "error": str(exc)}, 400)

        def _ingest(self) -> dict:
            ctype = self.headers.get("Content-Type") or ""
            body = self._read_body()
            if "multipart/form-data" in ctype:
                fields, files = parse_multipart(ctype, body)
                return handle_ingest(
                    jobs_root=jobs_root,
                    multipart_fields=fields,
                    multipart_files=files,
                )
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
            return handle_ingest(jobs_root=jobs_root, payload=payload)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                raise ValueError("empty body")
            if length > MAX_BODY:
                raise ValueError("payload too large")
            return self.rfile.read(length)

        def _read_body_as_json(self) -> dict:
            raw = self._read_body()
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON object required")
            return data

        def _send_json(self, data: dict, status: int = 200) -> None:
            blob = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def _send_under(self, root: Path, rel: str) -> None:
            if not rel or ".." in Path(rel).parts:
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            target = (root / rel).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            if not target.is_file():
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            self._send_file(target)

        def _send_file(self, path: Path) -> None:
            if not path.is_file():
                self._send_json({"ok": False, "error": "not found"}, 404)
                return
            data = path.read_bytes()
            mime, _ = mimetypes.guess_type(path.name)
            if path.suffix == ".js":
                mime = "text/javascript"
            elif path.suffix == ".glb":
                mime = "model/gltf-binary"
            elif path.suffix == ".css":
                mime = "text/css"
            elif path.suffix == ".json":
                mime = "application/json"
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")

    return WorkshopHandler


def run_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    web_root: Path | None = None,
    jobs_root: Path | None = None,
    examples_root: Path | None = None,
) -> ThreadingHTTPServer:
    root = repo_root()
    handler = make_handler(
        web_root=web_root or (root / "web-preview"),
        jobs_root=jobs_root or (root / "out" / "web-jobs"),
        examples_root=examples_root or (root / "refs" / "examples"),
    )
    httpd = ThreadingHTTPServer((host, port), handler)
    return httpd


def serve_in_thread(**kwargs: object) -> tuple[ThreadingHTTPServer, threading.Thread]:
    httpd = run_server(**kwargs)  # type: ignore[arg-type]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread
