from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from uuid import uuid4

import httpx

from crawler.config import Settings
from crawler.sources.registry import REGISTERED_SOURCES, STATIC_CATEGORIES
from crawler.sources.static_ai import gms_link_selector, gms_transformer
from crawler.sources.static_runner import HttpxFetcher, RegisteredSource, run_static_sources
from crawler.sources.static_sink import DetailsContentSink


def run_static_mode(
    settings: Settings,
    sources: Sequence[RegisteredSource] = REGISTERED_SOURCES,
    categories: Mapping[str, str] = STATIC_CATEGORIES,
) -> tuple[int, dict[str, object]]:
    run_id = str(uuid4())
    if not settings.crawler_ai_extraction_enabled or not settings.crawler_ai_publish_enabled:
        return 2, {
            "run_id": run_id,
            "status": "configuration_error",
            "error": "CRAWLER_AI_EXTRACTION_ENABLED and CRAWLER_AI_PUBLISH_ENABLED must be true",
        }
    if not any(source.terms_confirmed for source in sources):
        return 0, {"run_id": run_id, "status": "no_sources_registered"}
    api_key = settings.require_ai_api_key()
    sink = DetailsContentSink(settings.require_postgres())
    with httpx.Client(
        timeout=settings.http_timeout_seconds,
        follow_redirects=False,
        headers={"User-Agent": "DontStarveMZ-Crawling-Agent/0.1", "Accept": "text/html"},
    ) as client:
        report = run_static_sources(
            sources,
            HttpxFetcher(client),
            gms_link_selector(api_key, client),
            gms_transformer(api_key, client, categories),
            sink,
            run_id,
        )
    return (0 if report.status == "succeeded" else 1), {
        "run_id": run_id,
        "status": report.status,
        "sources": [asdict(outcome) for outcome in report.outcomes],
    }
