from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import httpx

from crawler.ai_run import run_ai_enrichment
from crawler.backend_client import BackendClient
from crawler.config import ConfigurationError, Settings
from crawler.enrichment_store import PostgreSQLEnrichmentStore
from crawler.postgres_sink import DirectContentSink, PostgreSQLCandidateSink
from crawler.private_run import collect
from crawler.run import RunSummary, run_sources
from crawler.sources.fixture import JsonFixtureSource
from crawler.sources.korea_policy_news import KoreaPolicyNewsSource
from crawler.sources.private_sites import SourceAccessError
from crawler.static_run import run_static_mode

_SIX_HOURS_SECONDS = 6 * 60 * 60


def _emit(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")), flush=True)


def _run_once(sources, *, dry_run: bool, sink=None) -> int:
    summary = run_sources(
        sources,
        run_id=str(uuid4()),
        dry_run=dry_run,
        sink=sink,
    )
    _emit(asdict(summary))
    return 0 if summary.status == "succeeded" else 1


def _run_every_six_hours(sources, sink) -> int:
    try:
        while True:
            _run_once(sources, dry_run=False, sink=sink)
            time.sleep(_SIX_HOURS_SECONDS)
    except KeyboardInterrupt:
        return 130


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
        help="persist selected source data to PostgreSQL",
    )
    run_mode.add_argument(
        "--ai-enrich",
        action="store_true",
        help="run the opt-in AI enrichment pipeline for private sites",
    )
    run_mode.add_argument(
        "--static-sources",
        action="store_true",
        help="run registered static boards once (needs AI extraction and publish flags)",
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        help="load normalized fixture data for --dry-run or --save-fixture",
    )
    parser.add_argument(
        "--source",
        choices=["korea-policy-news", "private-sites"],
        help="select the fixed policy article or Banksalad youth-loan articles",
    )
    parser.add_argument(
        "--every-six-hours",
        action="store_true",
        help="repeat --save-local --source every six hours until interrupted",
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
    if args.source is not None and not (args.dry_run or args.save_local or args.ai_enrich):
        parser.error("--source requires a run mode")
    if args.ai_enrich and args.source != "private-sites":
        parser.error("--ai-enrich requires --source private-sites")
    if args.save_local and args.source is None:
        parser.error("--save-local requires --source")
    if args.every_six_hours and not args.save_local:
        parser.error("--every-six-hours requires --save-local --source")
    if args.every_six_hours and args.source == "private-sites":
        parser.error("private sites run once per CronJob, not in a process loop")

    if args.static_sources and (args.source is not None or args.fixture is not None):
        parser.error("--static-sources cannot be combined with --source or --fixture")

    run_id = str(uuid4())
    if args.static_sources:
        try:
            code, payload = run_static_mode(Settings.from_env())
        except ConfigurationError as exc:
            _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
            return 2
        except Exception as exc:
            _emit({"run_id": run_id, "status": "failed", "error_type": type(exc).__name__})
            return 1
        _emit(payload)
        return code

    if args.ai_enrich:
        try:
            settings = Settings.from_env()
            if not settings.crawler_ai_extraction_enabled:
                _emit(
                    {
                        "run_id": run_id,
                        "status": "configuration_error",
                        "error": "CRAWLER_AI_EXTRACTION_ENABLED must be true",
                    }
                )
                return 2
            api_key = settings.require_ai_api_key()
            database_url = settings.require_postgres()
            store = PostgreSQLEnrichmentStore(database_url)
            store.ensure_ready()
        except ConfigurationError as exc:
            _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
            return 2
        try:
            with httpx.Client(
                timeout=settings.http_timeout_seconds,
                follow_redirects=False,
                headers={"User-Agent": "DontStarveMZ-Crawling-Agent/0.1", "Accept": "text/html"},
            ) as client:
                result = run_ai_enrichment(
                    store,
                    client,
                    api_key,
                    publish_enabled=settings.crawler_ai_publish_enabled,
                )
        except SourceAccessError as exc:
            _emit(
                {
                    "run_id": run_id,
                    "status": "source_stopped",
                    "source_status": exc.status,
                }
            )
            return 1
        except Exception as exc:
            _emit({"run_id": run_id, "status": "failed", "error_type": type(exc).__name__})
            return 1
        _emit(
            {
                "run_id": run_id,
                "status": "succeeded",
                "publish_enabled": settings.crawler_ai_publish_enabled,
                **result,
            }
        )
        return 0

    if args.source == "private-sites":
        if args.dry_run:

            class DrySink:
                def existing_keys(self, _codes):
                    return set()

                def submit(self, _run_id, candidates):
                    return len(candidates)

            sink = DrySink()
        else:
            try:
                settings = Settings.from_env()
                sink = DirectContentSink(settings.require_postgres())
            except ConfigurationError as exc:
                _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
                return 2
        try:
            candidate_count, submitted_count = collect(sink)
        except Exception as exc:
            _emit({"run_id": run_id, "status": "failed", "error_type": type(exc).__name__})
            return 1
        _emit(
            {
                "run_id": run_id,
                "status": "succeeded",
                "candidate_count": candidate_count,
                "submitted_count": 0 if args.dry_run else submitted_count,
                "dry_run": args.dry_run,
            }
        )
        return 0
    sources = []
    settings = None
    if args.fixture is not None:
        sources.append(JsonFixtureSource(args.fixture))
    if args.source == "korea-policy-news":
        try:
            settings = Settings.from_env()
        except ConfigurationError as exc:
            _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
            return 2
        sources.append(KoreaPolicyNewsSource(timeout_seconds=settings.http_timeout_seconds))

    if not sources:
        summary = run_sources(sources, run_id=run_id, dry_run=args.dry_run)
        _emit(asdict(summary))
        return 2

    if args.dry_run:
        return _run_once(sources, dry_run=True)

    if args.save_fixture or args.save_local:
        try:
            settings = settings or Settings.from_env()
            database_url = settings.require_postgres()
        except ConfigurationError as exc:
            _emit({"run_id": run_id, "status": "configuration_error", "error": str(exc)})
            return 2

        sink = PostgreSQLCandidateSink(database_url, publish_content=settings.publish_content)
        if args.every_six_hours:
            return _run_every_six_hours(sources, sink)
        return _run_once(sources, dry_run=False, sink=sink)

    try:
        settings = settings or Settings.from_env()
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
