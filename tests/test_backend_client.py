from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from crawler.backend_client import BackendClient, BackendSubmissionError
from crawler.models import Candidate


def candidate(item_id: str) -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": "YOUTHCENTER",
            "sourceItemId": item_id,
            "sourceUrl": f"https://example.invalid/policy/{item_id}",
            "collectedAt": "2026-12-11T00:00:00Z",
            "facts": {"benefitType": "TEST_ONLY"},
        }
    )


def test_client_sends_bearer_token_and_batches_candidates() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202, json={"received": True}, request=request)

    transport = httpx.MockTransport(handler)
    with BackendClient(
        "https://backend.example/api/internal/content-candidates/batch",
        SecretStr("test-token"),
        max_batch_items=1,
        transport=transport,
    ) as client:
        submitted = client.submit("run-1", [candidate("policy-0"), candidate("policy-1")])

    assert submitted == 2
    assert len(requests) == 2
    assert requests[0].headers["Authorization"] == "Bearer test-token"
    assert requests[0].url.path == "/api/internal/content-candidates/batch"
    first_payload = json.loads(requests[0].content)
    assert first_payload["runId"] == "run-1"
    assert first_payload["candidates"][0]["sourceItemId"] == "policy-0"


def test_client_does_not_retry_failed_batch_or_expose_response_body() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(202, json={"received": True}, request=request)
        return httpx.Response(503, text="test-token must not appear in errors", request=request)

    with BackendClient(
        "https://backend.example/api/internal/content-candidates/batch",
        "test-token",
        max_batch_items=1,
        transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(BackendSubmissionError) as error:
            client.submit("run-2", [candidate("policy-0"), candidate("policy-1")])

    assert calls == 2
    assert error.value.status_code == 503
    assert error.value.completed_count == 1
    assert "test-token" not in str(error.value)


def test_client_rejects_backend_urls_with_query_credentials() -> None:
    with pytest.raises(ValueError):
        BackendClient("https://backend.example/ingest?token=secret", "test-token")
