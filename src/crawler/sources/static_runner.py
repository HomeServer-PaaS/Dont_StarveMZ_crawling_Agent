from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from crawler.models import Candidate
from crawler.sources.static_board import SourcePolicy, article_id, canonical_url, parse_board
from crawler.sources.static_flow import OfflineArticle, selection_input, validate_selection
from crawler.sources.static_http import SourceStatusError, assess_response

_MAX_RESPONSE_BYTES = 400_000


@dataclass(frozen=True)
class FetchResult:
    status: int
    headers: Mapping[str, str]
    body: str | None


class Fetcher(Protocol):
    def get(self, url: str) -> FetchResult: ...


class Sink(Protocol):
    def existing_keys(self, source_codes: list[str]) -> set[tuple[str, str]]: ...

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int: ...


Selector = Callable[[str], object]
Transformer = Callable[[str, OfflineArticle], Candidate | None]


@dataclass(frozen=True)
class RegisteredSource:
    """A source is runnable only after its automated-use terms were confirmed by a person."""

    code: str
    policy: SourcePolicy
    terms_confirmed: bool = False

    def __post_init__(self) -> None:
        if not self.code.strip() or len(self.code) > 50:
            raise ValueError("Source code must be 1-50 characters")


@dataclass(frozen=True)
class RunLimits:
    max_requests_per_source: int = 8
    max_candidates_per_source: int = 3

    def __post_init__(self) -> None:
        if not 1 <= self.max_requests_per_source <= 50:
            raise ValueError("max_requests_per_source must be between 1 and 50")
        if not 1 <= self.max_candidates_per_source <= 3:
            raise ValueError("max_candidates_per_source must be between 1 and 3")


@dataclass
class SourceOutcome:
    source_code: str
    status: str
    requests: int = 0
    candidate_count: int = 0
    submitted_count: int = 0
    source_status: int | None = None
    error_type: str | None = None


@dataclass
class RunReport:
    run_id: str
    outcomes: list[SourceOutcome] = field(default_factory=list)

    @property
    def status(self) -> str:
        return (
            "succeeded"
            if all(
                item.status in {"succeeded", "skipped_terms_unconfirmed"} for item in self.outcomes
            )
            else "partial_failure"
        )


class _RequestBudget(Exception):
    pass


def _fetch_html(fetcher: Fetcher, url: str, outcome: SourceOutcome, limit: int) -> str:
    if outcome.requests >= limit:
        raise _RequestBudget
    outcome.requests += 1
    result = fetcher.get(url)
    response = assess_response(result.status, result.headers, result.body)
    if response.body is None:
        raise ValueError("Unexpected empty response")
    return response.body


def _collect_source(
    source: RegisteredSource,
    fetcher: Fetcher,
    selector: Selector,
    transformer: Transformer,
    known: set[tuple[str, str]],
    limits: RunLimits,
    outcome: SourceOutcome,
) -> list[Candidate]:
    policy = source.policy
    start = canonical_url(policy.start_url, policy)
    if start is None:
        raise ValueError("Start URL is outside the allowed source")
    queue = deque([(start, 0)])
    enqueued = {start}
    seen_ids: set[str] = set()
    candidates: list[Candidate] = []
    pages = 0

    while queue and pages < policy.max_pages and len(candidates) < limits.max_candidates_per_source:
        url, depth = queue.popleft()
        html = _fetch_html(fetcher, url, outcome, limits.max_requests_per_source)
        page = parse_board(html, url, policy)
        pages += 1
        selection = validate_selection(selector(selection_input(page)), page, policy)
        titles = {link.url: link.title for link in page.links}

        for article_url in selection.article_urls:
            if len(candidates) >= limits.max_candidates_per_source:
                break
            item_id = article_id(article_url, policy)
            if item_id in seen_ids or (source.code, item_id) in known:
                continue
            seen_ids.add(item_id)
            body_html = _fetch_html(fetcher, article_url, outcome, limits.max_requests_per_source)
            body = parse_board(body_html, article_url, policy).text
            if not body:
                continue
            candidate = transformer(
                source.code, OfflineArticle(titles[article_url], article_url, item_id, body)
            )
            if candidate is not None:
                candidates.append(candidate)

        if depth < policy.max_depth:
            for next_url in selection.next_page_urls:
                if next_url not in enqueued and len(enqueued) < policy.max_pages:
                    enqueued.add(next_url)
                    queue.append((next_url, depth + 1))
    return candidates


def run_static_sources(
    sources: Sequence[RegisteredSource],
    fetcher: Fetcher,
    selector: Selector,
    transformer: Transformer,
    sink: Sink,
    run_id: str,
    *,
    limits: RunLimits = RunLimits(),
) -> RunReport:
    report = RunReport(run_id)
    codes = [source.code for source in sources]
    if len(set(codes)) != len(codes):
        raise ValueError("Source codes must be unique")
    active = [source for source in sources if source.terms_confirmed]
    known = sink.existing_keys([source.code for source in active]) if active else set()

    for source in sources:
        outcome = SourceOutcome(source.code, "succeeded")
        report.outcomes.append(outcome)
        if not source.terms_confirmed:
            outcome.status = "skipped_terms_unconfirmed"
            continue
        try:
            candidates = _collect_source(
                source, fetcher, selector, transformer, known, limits, outcome
            )
            outcome.candidate_count = len(candidates)
            if candidates:
                outcome.submitted_count = sink.submit(run_id, candidates)
        except SourceStatusError as exc:
            outcome.status = "source_stopped"
            outcome.source_status = exc.status
        except _RequestBudget:
            outcome.status = "request_limit"
        except Exception as exc:
            outcome.status = "failed"
            outcome.error_type = type(exc).__name__
    return report


class HttpxFetcher:
    """Plain HTTP GET with no redirects and a response size cap. Not used unless wired in."""

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def get(self, url: str) -> FetchResult:
        with self._client.stream("GET", url, follow_redirects=False) as response:
            content_length = response.headers.get("content-length")
            if (
                content_length
                and content_length.isdigit()
                and int(content_length) > _MAX_RESPONSE_BYTES
            ):
                raise ValueError("Response is too large")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > _MAX_RESPONSE_BYTES:
                    raise ValueError("Response is too large")
                chunks.append(chunk)
            body = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
            return FetchResult(response.status_code, dict(response.headers), body or None)
