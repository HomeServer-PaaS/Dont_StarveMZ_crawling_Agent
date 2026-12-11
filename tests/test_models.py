from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from crawler.models import Candidate


def candidate_data() -> dict[str, object]:
    return {
        "sourceCode": "YOUTHCENTER",
        "sourceItemId": "policy-001",
        "sourceUrl": "https://example.invalid/policy/001",
        "collectedAt": "2026-12-11T00:00:00Z",
        "facts": {"benefitType": "NATIONAL_YOUTH", "eligibility": {"minimumAge": 19}},
    }


def test_candidate_serializes_only_normalized_source_fields() -> None:
    candidate = Candidate.model_validate(candidate_data())

    payload = candidate.model_dump(mode="json", by_alias=True, exclude_none=True)

    assert payload["sourceCode"] == "YOUTHCENTER"
    assert payload["sourceItemId"] == "policy-001"
    assert payload["facts"]["eligibility"] == {"minimumAge": 19}
    assert "title" not in payload
    assert "body" not in payload


def test_candidate_accepts_snake_case_python_fields() -> None:
    candidate = Candidate(
        source_code="YOUTHCENTER",
        source_item_id="policy-001",
        source_url="https://example.invalid/policy/001",
        collected_at=datetime(2026, 12, 11, tzinfo=UTC),
        facts={"benefitType": "NATIONAL_YOUTH"},
    )

    assert candidate.source_code == "YOUTHCENTER"


@pytest.mark.parametrize("field", ["sourceCode", "sourceItemId"])
def test_candidate_rejects_blank_identifiers(field: str) -> None:
    data = candidate_data()
    data[field] = "   "

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)


def test_candidate_rejects_url_credentials() -> None:
    data = candidate_data()
    data["sourceUrl"] = "https://user:password@example.invalid/policy/001"

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)


@pytest.mark.parametrize(
    "query",
    [
        "openApiVlak=secret",
        "serviceKey=secret",
        "X-API-Key=secret",
        "client.secret=secret",
        "session_token=secret",
        "authorization=Bearer",
        "token=",
    ],
)
def test_candidate_rejects_authentication_query_parameters(query: str) -> None:
    data = candidate_data()
    data["sourceUrl"] = f"https://example.invalid/policy/001?{query}"

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)


@pytest.mark.parametrize("query", ["author=alice", "tokenType=Bearer"])
def test_candidate_allows_non_authentication_query_parameters(query: str) -> None:
    data = candidate_data()
    data["sourceUrl"] = f"https://example.invalid/policy/001?{query}"

    candidate = Candidate.model_validate(data)

    assert candidate.source_url.query == query


def test_candidate_rejects_naive_collection_time() -> None:
    data = candidate_data()
    data["collectedAt"] = "2026-12-11T00:00:00"

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)


def test_candidate_rejects_non_json_and_non_finite_facts() -> None:
    data = candidate_data()
    data["facts"] = {"unsupported": object()}

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)

    data["facts"] = {"notFinite": float("nan")}
    with pytest.raises(ValidationError):
        Candidate.model_validate(data)


def test_candidate_rejects_unknown_top_level_fields() -> None:
    data = candidate_data()
    data["title"] = "Backend-generated field"

    with pytest.raises(ValidationError):
        Candidate.model_validate(data)
