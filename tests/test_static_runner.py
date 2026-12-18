import json
from datetime import UTC, datetime

import httpx
import pytest

from crawler.models import Candidate
from crawler.sources.static_board import SourcePolicy, article_id
from crawler.sources.static_flow import OfflineArticle
from crawler.sources.static_runner import (
    FetchResult,
    HttpxFetcher,
    RegisteredSource,
    RunLimits,
    run_static_sources,
)

BASE = "https://benefits.example.org"


def _policy(**kwargs) -> SourcePolicy:
    return SourcePolicy(
        start_url=f"{BASE}/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
        max_pages=2,
        max_depth=1,
        max_articles=5,
        **kwargs,
    )


HTML = {"content-type": "text/html; charset=utf-8"}
PAGES = {
    f"{BASE}/board": '<a href="/article/1">글1</a><a href="/article/2">글2</a>'
    '<a href="/board?page=2">다음</a>',
    f"{BASE}/board?page=2": '<a href="/article/3">글3</a>',
    f"{BASE}/article/1": "<p>본문 하나</p>",
    f"{BASE}/article/2": "<p>본문 둘</p>",
    f"{BASE}/article/3": "<p>본문 셋</p>",
}


class FakeFetcher:
    def __init__(self, pages=PAGES, status=200):
        self.pages, self.status, self.urls = pages, status, []

    def get(self, url):
        self.urls.append(url)
        return FetchResult(self.status, HTML, self.pages.get(url))


class FakeSink:
    def __init__(self, existing=()):
        self.existing, self.submitted, self.asked = set(existing), [], []

    def existing_keys(self, codes):
        self.asked.append(codes)
        return self.existing

    def submit(self, run_id, candidates):
        self.submitted.append(list(candidates))
        return len(candidates)


def _select_all(text):
    links = json.loads(text)["links"]
    return {
        "article_indices": [x["index"] for x in links if "/article/" in x["url"]],
        "next_page_indices": [x["index"] for x in links if "/board?" in x["url"]],
    }


def _transform(code, article: OfflineArticle):
    return Candidate(
        sourceCode=code,
        sourceItemId=article.item_id,
        sourceUrl=article.url,
        collectedAt=datetime(2026, 1, 1, tzinfo=UTC),
        facts={"title": article.title},
    )


def _run(sources, fetcher=None, sink=None, transformer=_transform, limits=RunLimits()):
    return run_static_sources(
        sources,
        fetcher or FakeFetcher(),
        _select_all,
        transformer,
        sink or FakeSink(),
        "r1",
        limits=limits,
    )


def test_unconfirmed_source_is_never_requested() -> None:
    fetcher, sink = FakeFetcher(), FakeSink()
    report = _run([RegisteredSource("A", _policy())], fetcher, sink)
    assert fetcher.urls == [] and sink.asked == [] and sink.submitted == []
    assert report.outcomes[0].status == "skipped_terms_unconfirmed"
    assert report.status == "succeeded"


def test_collects_new_articles_up_to_cap_and_submits_once() -> None:
    sink = FakeSink()
    report = _run([RegisteredSource("A", _policy(), terms_confirmed=True)], sink=sink)
    assert [c.source_item_id for c in sink.submitted[0]] == [
        article_id(f"{BASE}/article/{n}", _policy()) for n in (1, 2, 3)
    ]
    assert report.outcomes[0].candidate_count == 3
    assert report.outcomes[0].submitted_count == 3


def test_known_items_are_not_fetched_again() -> None:
    policy = _policy()
    known = {("A", article_id(f"{BASE}/article/1", policy))}
    fetcher, sink = FakeFetcher(), FakeSink(known)
    _run([RegisteredSource("A", policy, terms_confirmed=True)], fetcher, sink)
    assert f"{BASE}/article/1" not in fetcher.urls
    assert len(sink.submitted[0]) == 2


def test_candidate_cap_and_request_limit() -> None:
    sink = FakeSink()
    source = RegisteredSource("A", _policy(), terms_confirmed=True)
    _run([source], sink=sink, limits=RunLimits(max_candidates_per_source=1))
    assert len(sink.submitted[0]) == 1
    fetcher = FakeFetcher()
    report = _run([source], fetcher, limits=RunLimits(max_requests_per_source=2))
    assert len(fetcher.urls) == 2
    assert report.outcomes[0].status == "request_limit"
    assert report.status == "partial_failure"


@pytest.mark.parametrize("status", [403, 429, 500])
def test_blocked_source_stops_without_affecting_others(status: int) -> None:
    class Mixed(FakeFetcher):
        def get(self, url):
            if "other.example.org" in url:
                return FetchResult(
                    200, HTML, '<a href="/article/9">글9</a>' if "board" in url else "<p>x</p>"
                )
            return FetchResult(status, HTML, None)

    other = SourcePolicy(
        start_url="https://other.example.org/board",
        allowed_hosts=("other.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
    )
    sink = FakeSink()
    report = _run(
        [RegisteredSource("A", _policy(), True), RegisteredSource("B", other, True)],
        Mixed(),
        sink,
    )
    assert report.outcomes[0].status == "source_stopped"
    assert report.outcomes[0].source_status == status
    assert report.outcomes[1].status == "succeeded"
    assert len(sink.submitted) == 1


def test_selector_and_transformer_failures_are_isolated() -> None:
    def bad_selector(_text):
        return {"article_indices": [99], "next_page_indices": []}

    report = run_static_sources(
        [RegisteredSource("A", _policy(), True)],
        FakeFetcher(),
        bad_selector,
        _transform,
        FakeSink(),
        "r1",
    )
    assert report.outcomes[0].status == "failed"
    assert report.outcomes[0].error_type == "ValueError"
    sink = FakeSink()
    _run([RegisteredSource("A", _policy(), True)], sink=sink, transformer=lambda c, a: None)
    assert sink.submitted == []


def test_duplicate_codes_rejected() -> None:
    with pytest.raises(ValueError):
        _run([RegisteredSource("A", _policy(), True), RegisteredSource("A", _policy(), True)])


def test_httpx_fetcher_has_no_redirects_and_size_cap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redir":
            return httpx.Response(302, headers={"location": "https://evil.example.org/"})
        if request.url.path == "/big":
            return httpx.Response(200, content=b"a" * 500_000, headers=HTML)
        return httpx.Response(200, content="안녕".encode(), headers=HTML)

    fetcher = HttpxFetcher(httpx.Client(transport=httpx.MockTransport(handler)))
    assert fetcher.get(f"{BASE}/ok").body == "안녕"
    assert fetcher.get(f"{BASE}/redir").status == 302
    with pytest.raises(ValueError):
        fetcher.get(f"{BASE}/big")
