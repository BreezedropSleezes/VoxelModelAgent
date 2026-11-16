"""svox CLI — batch voxel pipeline MVP."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from svox import __version__
from svox.normalize import load_manifest, normalize_job
from svox.pipeline import execute


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="svox", description="Stonehearth-flavored voxel batch pipeline (MVP)")
    p.add_argument("--version", action="version", version=f"svox {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="normalize → generate → stylize → export → validate")
    run.add_argument("--manifest", "-m", type=str, help="YAML job manifest")
    run.add_argument("--text", type=str, help="free-text description (optional)")
    run.add_argument("--theme", type=str, help="carrot|crate|stew|basket")
    run.add_argument("--size", type=str, help="W,H,D e.g. 12,20,12")
    run.add_argument("--seed", type=int, help="RNG seed")
    run.add_argument("--formats", type=str, default=None, help="comma list: vox,qb,glb")
    run.add_argument("--out", "-o", type=str, required=True, help="output directory")
    run.add_argument("--id", type=str, help="job id / output stem")
    run.add_argument("--backend", type=str, default=None)
    run.add_argument("--front", type=str, help="orthographic front view image")
    run.add_argument("--side", type=str, help="orthographic side view image")
    run.add_argument("--top", type=str, help="orthographic top view image")
    run.add_argument("--skip-validate", action="store_true")
    run.add_argument("--json", action="store_true", help="print machine-readable result")

    sub.add_parser("themes", help="list built-in procedural themes")

    serve = sub.add_parser("serve", help="open the voxel workshop HUD (chat + preview)")
    serve.add_argument("--host", type=str, default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--out", type=str, default="out/web-jobs", help="job output directory")
    return p


def cmd_themes() -> int:
    from svox.generate import GENERATORS
    from svox.normalize import THEME_DEFAULTS

    for name in sorted(GENERATORS):
        d = THEME_DEFAULTS.get(name, {})
        print(f"{name:10s} category={d.get('category','?')} size={d.get('size')}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest) if args.manifest else None
    formats = [f.strip() for f in args.formats.split(",")] if args.formats else None
    size = args.size
    job = normalize_job(
        manifest=manifest,
        text=args.text,
        theme=args.theme,
        size=size,
        seed=args.seed,
        formats=formats,
        backend=args.backend,
        job_id=args.id,
        image_front=args.front,
        image_side=args.side,
        image_top=args.top,
        base_dir=None if args.manifest else Path.cwd(),
    )

    result = execute(job, args.out)
    report = result["validate"]
    written = result["outputs"]

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"job={job.id} backend={job.params.backend} theme={job.params.theme} "
            f"seed={job.seed} filled={result['filled']} size={tuple(result['size'])}"
        )
        for k, v in written.items():
            path = Path(v)
            print(f"  {k}: {path} ({path.stat().st_size} bytes)")
        for w in report["warnings"]:
            print(f"  warning: {w}")
        if not report["ok"]:
            for e in report["errors"]:
                print(f"  error: {e}", file=sys.stderr)

    if not args.skip_validate and not report["ok"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "themes":
        return cmd_themes()
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "serve":
        return cmd_serve(args)
    parser.error(f"unknown command {args.cmd}")
    return 2


def cmd_serve(args: argparse.Namespace) -> int:
    from svox.serve import run_server

    host = args.host
    port = int(args.port)
    httpd = run_server(host=host, port=port, jobs_root=Path(args.out))
    url = f"http://{host}:{port}/"
    print(f"炉素工坊 {url}", flush=True)
    print("Ctrl+C 结束", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
