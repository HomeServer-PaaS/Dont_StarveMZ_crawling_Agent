from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from crawler.backend_client import BackendClient
from crawler.config import ConfigurationError, Settings
from crawler.postgres_sink import PostgreSQLCandidateSink
from crawler.run import RunSummary, run_sources
from crawler.sources.fixture import JsonFixtureSource
from crawler.sources.korea_policy_news import KoreaPolicyNewsSource


def _emit(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crawler")
    run_mode = parser.add_mutually_exclusive_group()
    run_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and count candidates without submitting them to a sink",
    )
    run_mode.add_argument(
        "--save-fixture",
        action="store_true",
        help="persist the explicit fixture to the local PostgreSQL test database",
    )
    run_mode.add_argument(
        "--save-local",
        action="store_true",
        help="persist selected official page sources to local PostgreSQL",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        help="load normalized fixture data for --dry-run or --save-fixture",
    )
    parser.add_argument(
        "--source",
        choices=["korea-policy-news"],
        help="select one approved official HTML page source",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)

    if args.fixture is not None and args.source is not None:
        parser.error("--fixture cannot be combined with --source")
    if args.fixture is not None and not (args.dry_run or args.save_fixture):
        parser.error("--fixture requires --dry-run or --save-fixture")
    if args.save_fixture and args.fixture is None:
        parser.error("--save-fixture requires --fixture")
    if args.source is not None and not (args.dry_run or args.save_local):
        parser.error("--source requires --dry-run or --save-local")
    if args.save_local and args.source is None:
        parser.error("--save-local requires --source")

    run_id = str(uuid4())
    settings = Settings.from_env()
    sources = []
    if args.fixture is not None:
        sources.append(JsonFixtureSource(args.fixture))
    if args.source == "korea-policy-news":
        sources.append(KoreaPolicyNewsSource(timeout_seconds=settings.http_timeout_seconds))

    if not sources:
        summary = run_sources(sources, run_id=run_id, dry_run=args.dry_run)
        _emit(asdict(summary))
        return 2

    if args.dry_run:
        summary = run_sources(sources, run_id=run_id, dry_run=True)
        _emit(asdict(summary))
        return 0 if summary.status == "succeeded" else 1

    if args.save_fixture or args.save_local:
        try:
            database_url = settings.require_postgres()
        except ConfigurationError as exc:
            _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
            return 2

        summary = run_sources(
            sources,
            run_id=run_id,
            dry_run=False,
            sink=PostgreSQLCandidateSink(database_url),
        )
        _emit(asdict(summary))
        return 0 if summary.status == "succeeded" else 1

    try:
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
