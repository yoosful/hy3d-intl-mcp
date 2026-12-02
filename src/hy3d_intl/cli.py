"""English command line. Generation is dry-run unless --execute is explicitly supplied."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from .core import APIError, Config, GlobalClient, build_request, capabilities, check_config, preview
from .discovery import list_models


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hy3d-intl", description="Tencent HY 3D Global MCP/CLI")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("capabilities", help="List model versions and supported modes; no network")
    commands.add_parser("check-config", help="Check credential presence; no network")
    models = commands.add_parser("models", help="Current TokenHub HY3D catalog; offline by default")
    models.add_argument(
        "--live", action="store_true", help="Read-only query using existing thcli login"
    )
    models.add_argument(
        "--check-access", action="store_true", help="Also query activation/funding; requires --live"
    )
    models.add_argument(
        "--region", default="ap-singapore", help="Explicit discovery region; default ap-singapore"
    )
    models.add_argument(
        "--profile", help="Existing thcli international profile; does not change defaults"
    )
    generate = commands.add_parser(
        "generate", help="Preview by default; --execute submits one paid job"
    )
    generate.add_argument(
        "--model", choices=["3.0", "3.1"], required=True, help="Explicit model version"
    )
    generate.add_argument("--prompt")
    images = generate.add_mutually_exclusive_group()
    images.add_argument("--image-url", help="HTTPS URL reachable by Tencent")
    images.add_argument("--image-path", help="Absolute local image file path")
    images.add_argument(
        "--image-base64", help="Raw base64 image (prefer --image-path to avoid shell history)"
    )
    generate.add_argument(
        "--generate-type", choices=["Normal", "LowPoly", "Geometry", "Sketch"], default="Normal"
    )
    generate.add_argument("--enable-pbr", action="store_true")
    generate.add_argument("--face-count", type=int)
    generate.add_argument("--polygon-type", choices=["triangle", "quadrilateral"])
    generate.add_argument(
        "--multi-view-json",
        help="JSON array of objects with view and image_url/image_path/image_base64",
    )
    generate.add_argument(
        "--execute", action="store_true", help="Submit one potentially billable job; no retries"
    )
    generate.add_argument(
        "--receipt", type=Path, help="New private receipt file; REQUIRED with --execute"
    )
    for command in ("query", "wait"):
        sub = commands.add_parser(command, help="Query the original job only; never submit")
        sub.add_argument("job_id")
        sub.add_argument("--region", help="Must match the original submission region")
        if command == "wait":
            sub.add_argument("--max-queries", type=int, default=3)
            sub.add_argument("--interval-seconds", type=float, default=10)
    generate.add_argument(
        "--region", help="Default: environment TENCENTCLOUD_REGION, otherwise ap-singapore"
    )
    return parser


def _write_receipt(stream, result: dict) -> None:
    json.dump(result, stream, ensure_ascii=False, indent=2)
    stream.write("\n")
    stream.flush()
    os.fsync(stream.fileno())


def _replace_receipt(path: Path, result: dict) -> None:
    """Replace only our reserved receipt, after the full new record is durable."""
    fd, temporary = tempfile.mkstemp(prefix=".hy3d-receipt-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            _write_receipt(stream, result)
        os.replace(temporary, path)
    finally:
        # Preserve the reserved receipt if writing or replacing the temporary file fails.
        if os.path.exists(temporary):
            os.unlink(temporary)


def _generate(args, config: Config) -> dict:
    body = build_request(
        model=args.model,
        prompt=args.prompt,
        image_url=args.image_url,
        image_path=args.image_path,
        image_base64=args.image_base64,
        generate_type=args.generate_type,
        enable_pbr=args.enable_pbr,
        face_count=args.face_count,
        polygon_type=args.polygon_type,
        multi_view_images=json.loads(args.multi_view_json) if args.multi_view_json else None,
    )
    planned = preview(body, config)
    if not args.execute:
        if args.receipt is not None:
            raise ValueError("--receipt is only used with --execute; dry-run prints the request")
        return planned
    if args.receipt is None:
        raise ValueError("--receipt is required with --execute to preserve the original attempt")
    # Reserve the output BEFORE any network call. Never overwrite a pre-existing file.
    fd = os.open(args.receipt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        _write_receipt(
            stream,
            {
                "attempt_state": "prepared_not_confirmed_submitted",
                "request_evidence": planned["request_evidence"],
            },
        )
    try:
        result = GlobalClient(config).submit(body)
    except (APIError, ValueError, KeyboardInterrupt) as exc:
        code = exc.code if isinstance(exc, APIError) else type(exc).__name__
        failure = {
            "attempt_state": "submission_not_confirmed",
            "request_evidence": planned["request_evidence"],
            "error": {
                "code": code,
                "message": "Submission failed or was interrupted; consult terminal diagnostics.",
                "request_id": exc.request_id if isinstance(exc, APIError) else None,
            },
            "next_step": "Check the original operation; do not resubmit automatically.",
        }
        try:
            _replace_receipt(args.receipt, failure)
        except (OSError, KeyboardInterrupt):
            print(json.dumps(failure, ensure_ascii=False, indent=2))
            raise ValueError(
                f"{exc}. Failure receipt could not be persisted. "
                "Prepared record retained; do not resubmit automatically."
            ) from exc
        raise ValueError(f"{exc}. Original attempt saved; do not resubmit automatically.") from exc
    try:
        _replace_receipt(args.receipt, {"attempt_state": "submission_receipt_received", **result})
    except (OSError, KeyboardInterrupt) as exc:
        # The task already exists. Never hide its ID behind a disk error.
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise ValueError(
            "Submission accepted, but receipt persistence failed. "
            "Save the JobId/RequestId printed above. Prepared record retained; do not resubmit."
        ) from exc
    return result


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "models":
            result = list_models(
                live=args.live,
                check_access=args.check_access,
                region=args.region,
                profile=args.profile,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        config = Config.from_env()
        if getattr(args, "region", None):
            config = Config(args.region, config.timeout_seconds)
        if args.command == "capabilities":
            result = capabilities()
        elif args.command == "check-config":
            result = check_config(config)
        elif args.command == "generate":
            result = _generate(args, config)
        elif args.command == "query":
            result = GlobalClient(config).query(args.job_id)
        else:
            result = GlobalClient(config).wait(
                args.job_id, max_queries=args.max_queries, interval_seconds=args.interval_seconds
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("provider_response", {}).get("Status") == "FAIL" else 0
    except (ValueError, OSError, APIError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
