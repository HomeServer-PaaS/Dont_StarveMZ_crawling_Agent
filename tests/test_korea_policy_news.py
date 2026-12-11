from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from crawler.sources.korea_policy_news import (
    ARTICLE_URL,
    KoreaPolicyNewsError,
    KoreaPolicyNewsSource,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "korea-policy-news.html"


def _response(body: bytes, request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "text/html; charset=utf-8"},
        content=body,
        request=request,
    )


def test_source_fetches_one_attributed_text_candidate_without_media() -> None:
    fixture = _FIXTURE.read_bytes()
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _response(fixture, request)

    source = KoreaPolicyNewsSource(transport=httpx.MockTransport(respond))
    candidates = source.fetch()

    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == ARTICLE_URL
    assert requests[0].headers["user-agent"].startswith("DontStarveMZ-Crawling-Agent/")
    assert len(candidates) == 1

    candidate = candidates[0]
    posting = candidate.facts["posting"]
    assert candidate.source_code == "KOREA_POLICY_NEWS"
    assert candidate.source_item_id == "148970791"
    assert str(candidate.source_url) == ARTICLE_URL
    assert candidate.source_published_at is None
    assert candidate.facts["sourcePublishedDate"] == "2026-08-28"
    assert candidate.facts["policyTargetYear"] == 2027
    assert candidate.facts["license"] == {
        "name": "Korea Open Government License Type 1",
        "scope": "text only",
        "attributionRequired": True,
    }
    assert posting["title"] == "내년 청년정책 지원 확대 계획"
    assert posting["category"] == "국가 청년 지원 계획"
    assert "2027년 청년정책 투자와 지원을 확대하는 계획" in posting["summary"]
    assert "허가되지 않은 이미지 캡션" not in posting["body"]
    assert "이미지 텍스트" not in posting["body"]
    assert "not article text" not in posting["body"]
    assert "contact@example.invalid" not in posting["body"]
    assert "2027년 정책 계획" in posting["body"]
    assert "출처: 대한민국 정책브리핑" in posting["body"]
    assert "공공누리 제1유형(출처표시)" in posting["body"]


def test_source_fails_closed_when_text_license_mark_disappears() -> None:
    fixture = _FIXTURE.read_bytes().replace("공공누리 제1유형".encode(), "공공누리 미확인".encode())
    source = KoreaPolicyNewsSource(
        transport=httpx.MockTransport(lambda request: _response(fixture, request))
    )

    with pytest.raises(KoreaPolicyNewsError, match="license"):
        source.fetch()


def test_source_fails_closed_when_canonical_item_id_changes() -> None:
    fixture = _FIXTURE.read_bytes().replace(b"newsId=148970791", b"newsId=999999999")
    source = KoreaPolicyNewsSource(
        transport=httpx.MockTransport(lambda request: _response(fixture, request))
    )

    with pytest.raises(KoreaPolicyNewsError, match="canonical URL"):
        source.fetch()


def test_source_fails_without_retry_after_http_error() -> None:
    requests: list[httpx.Request] = []

    def reject(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, request=request)

    source = KoreaPolicyNewsSource(transport=httpx.MockTransport(reject))

    with pytest.raises(KoreaPolicyNewsError, match="HTTP 429"):
        source.fetch()

    assert len(requests) == 1
