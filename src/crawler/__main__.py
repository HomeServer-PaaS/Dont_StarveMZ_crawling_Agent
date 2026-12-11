from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from crawler.backend_client import BackendClient
from crawler.config import ConfigurationError, Settings
from crawler.run import RunSummary, run_sources
from crawler.sources.fixture import JsonFixtureSource


def _emit(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crawler")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and count candidates without submitting them to the Backend",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        help="load normalized test candidates; only allowed with --dry-run",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.fixture is not None and not args.dry_run:
        parser.error("--fixture is only available with --dry-run")

    run_id = str(uuid4())
    sources = [JsonFixtureSource(args.fixture)] if args.fixture is not None else []
    if not sources:
        summary = run_sources(sources, run_id=run_id, dry_run=args.dry_run)
        _emit(asdict(summary))
        return 2

    if args.dry_run:
        summary = run_sources(sources, run_id=run_id, dry_run=True)
        _emit(asdict(summary))
        return 0 if summary.status == "succeeded" else 1

    try:
        settings = Settings.from_env()
        ingest_url, token = settings.require_backend()
    except ConfigurationError as exc:
        _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
        return 2

    try:
        with BackendClient(
            ingest_url,
            token,
            timeout_seconds=settings.http_timeout_seconds,
            max_batch_items=settings.backend_max_batch_items,
        ) as sink:
            summary: RunSummary = run_sources(
                sources,
                run_id=run_id,
                dry_run=False,
                sink=sink,
            )
    except ValueError as exc:
        _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
        return 2

    _emit(asdict(summary))
    return 0 if summary.status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
