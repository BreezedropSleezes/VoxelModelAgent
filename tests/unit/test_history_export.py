"""Unit tests for Web HUD history job library and ZIP export endpoints."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from svox.serve import serve_in_thread


def _get_json(url: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=5) as res:
            return res.status, json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_history_list_get_and_zip_export(tmp_path: Path) -> None:
    web_root = tmp_path / "web"
    web_root.mkdir()
    (web_root / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    jobs_root = tmp_path / "jobs"
    jobs_root.mkdir()
    # Hidden file should never appear in jobs list or zip
    (jobs_root / ".runtime-config.json").write_text('{"mode":"mock"}', encoding="utf-8")

    jid = "job-test-1001"
    jdir = jobs_root / jid
    (jdir / "s3").mkdir(parents=True)
    (jdir / "input_bundle.json").write_text(
        json.dumps({"route": "research_then_concept", "intent": {"prompt": "一只橙色南瓜", "seed": 42}}),
        encoding="utf-8",
    )
    (jdir / "fsm.json").write_text(
        json.dumps({"schema": "svox.fsm.v1", "job_id": jid, "state": "done", "updated_at": "2026-12-21T00:00:00Z"}),
        encoding="utf-8",
    )
    (jdir / f"{jid}.qb").write_bytes(b"QB_DATA")
    (jdir / f"{jid}.vox").write_bytes(b"VOX_DATA")
    (jdir / f"{jid}.glb").write_bytes(b"glTF_DATA")
    (jdir / f"{jid}.job.json").write_text(
        json.dumps({"job": {"params": {"size": [24, 24, 24]}}, "volume_meta": {"stylize": {"filled": 3210}}}),
        encoding="utf-8",
    )
    for view in ("front", "side", "top"):
        (jdir / "s3" / f"{view}.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    httpd, _thread = serve_in_thread(
        host="127.0.0.1",
        port=0,
        web_root=web_root,
        jobs_root=jobs_root,
        examples_root=tmp_path,
    )
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        st, lst = _get_json(f"{base}/api/jobs")
        assert st == 200 and lst["ok"] is True
        ids = [item["id"] for item in lst["jobs"]]
        assert ids == [jid]
        assert lst["jobs"][0]["prompt"] == "一只橙色南瓜"
        assert lst["jobs"][0]["filled"] == 3210
        assert lst["jobs"][0]["downloads"]["zip"] == f"/api/jobs/{jid}/export.zip"

        st, detail = _get_json(f"{base}/api/jobs/{jid}")
        assert st == 200 and detail["ok"] is True
        assert detail["s3"]["views"]["front"] == f"/jobs/{jid}/s3/front.png"
        assert detail["s4"]["qb"] == f"/jobs/{jid}/{jid}.qb"
        assert detail["s4"]["vox"] == f"/jobs/{jid}/{jid}.vox"

        st404, _ = _get_json(f"{base}/api/jobs/job-missing-999")
        assert st404 == 404

        with urllib.request.urlopen(f"{base}/api/jobs/{jid}/export.zip", timeout=5) as res:
            assert res.status == 200
            assert "application/zip" in (res.headers.get("Content-Type") or "")
            blob = res.read()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            names = set(zf.namelist())
            assert f"{jid}.qb" in names
            assert f"{jid}.vox" in names
            assert f"{jid}.glb" in names
            assert "s3/front.png" in names
            assert ".runtime-config.json" not in names
    finally:
        httpd.shutdown()
        httpd.server_close()
