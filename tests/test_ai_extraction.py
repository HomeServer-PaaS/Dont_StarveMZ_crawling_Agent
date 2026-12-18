import json

import httpx
import pytest

from crawler.ai_extraction import (
    AIResponseError,
    build_details,
    extract_article_claims,
    select_listing_ids,
)
from crawler.sources.private_sites import Listing

_BODY = "만 19~34세 무주택 청년 세대주를 위한 지원입니다. 기본금리는 연 2.2~3.3%입니다."


def _claim_response():
    return {
        "relevance": "relevant",
        "claims": [
            {
                "field": "eligibility",
                "value": "만 19~34세 무주택 청년 세대주",
                "evidence": "만 19~34세 무주택 청년 세대주를 위한 지원입니다.",
            },
            {
                "field": "benefits",
                "value": {"label": "금리", "value": "연 2.2~3.3%"},
                "evidence": "기본금리는 연 2.2~3.3%입니다.",
            },
        ],
    }


def test_build_details_maps_only_verifiable_claims() -> None:
    status, details = build_details(
        extract_article_claims(
            "청년 지원",
            _BODY,
            "fixture-key",
            httpx.Client(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(
                        200,
                        json={"output_text": json.dumps(_claim_response(), ensure_ascii=False)},
                    )
                )
            ),
        ),
        _BODY,
    )

    assert status == "RELEVANT"
    assert details is not None
    assert details.schema_version == 1
    assert details.eligibility == ["만 19~34세 무주택 청년 세대주"]
    assert details.benefits[0].label == "금리"
    assert details.benefits[0].value == "연 2.2~3.3%"
    assert details.conditions == []


def test_irrelevant_hash_is_a_terminal_evaluation() -> None:
    body = "일반 상품 후기입니다."
    payload = {"relevance": "irrelevant", "claims": []}

    status, details = build_details(
        extract_article_claims(
            "상품 후기",
            body,
            "fixture-key",
            httpx.Client(
                transport=httpx.MockTransport(
                    lambda _request: httpx.Response(200, json={"output_text": json.dumps(payload)})
                )
            ),
        ),
        body,
    )

    assert status == "IRRELEVANT"
    assert details is None


def test_evidence_must_be_an_exact_substring_of_normalized_source() -> None:
    payload = _claim_response()
    payload["claims"][0]["evidence"] = "만 19~34세 무주택 세대주"
    body = _BODY
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200, json={"output_text": json.dumps(payload, ensure_ascii=False)}
            )
        )
    )

    response = extract_article_claims("청년 지원", body, "fixture-key", client)
    with pytest.raises(AIResponseError, match="Evidence does not occur"):
        build_details(response, body)


def test_conflicting_single_value_claims_fail_closed() -> None:
    payload = {
        "relevance": "relevant",
        "claims": [
            {
                "field": "period.startDate",
                "value": "2026-01-01",
                "evidence": "시작일은 2026-01-01입니다.",
            },
            {
                "field": "period.startDate",
                "value": "2026-02-01",
                "evidence": "다시 시작하는 날짜는 2026-02-01입니다.",
            },
            {
                "field": "benefits",
                "value": {"label": "금리", "value": "연 2.2~3.3%"},
                "evidence": "기본금리는 연 2.2~3.3%입니다.",
            },
        ],
    }
    body = (
        "시작일은 2026-01-01입니다. 다시 시작하는 날짜는 2026-02-01입니다. "
        "기본금리는 연 2.2~3.3%입니다."
    )
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200, json={"output_text": json.dumps(payload, ensure_ascii=False)}
            )
        )
    )

    response = extract_article_claims("청년 지원", body, "fixture-key", client)
    with pytest.raises(AIResponseError, match="Conflicting values"):
        build_details(response, body)


def test_listing_selection_accepts_only_ids_from_input() -> None:
    items = [
        Listing("BANKSALAD", "1", "청년 지원", "https://www.banksalad.com/articles/one"),
        Listing("BANKSALAD", "2", "통신 할인", "https://www.banksalad.com/articles/two"),
    ]
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={"output_text": json.dumps({"selected_ids": ["BANKSALAD:2"]})},
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        selected = select_listing_ids(items, "fixture-key", client)

    assert selected == ["BANKSALAD:2"]
    assert "Authorization" in seen[0].headers
