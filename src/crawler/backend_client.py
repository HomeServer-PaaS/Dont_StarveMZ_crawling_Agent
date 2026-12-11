from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Self

import httpx
from pydantic import SecretStr

from crawler.config import validate_backend_url
from crawler.models import Candidate


class BackendSubmissionError(RuntimeError):
    def __init__(
        self,
        status_code: int | None = None,
        *,
        completed_count: int = 0,
    ) -> None:
        self.status_code = status_code
        self.completed_count = completed_count
        if status_code is None:
            message = "Backend request failed because the service could not be reached"
        else:
            message = f"Backend request failed with HTTP status {status_code}"
        super().__init__(message)


class BackendClient:
    def __init__(
        self,
        ingest_url: str,
        agent_token: SecretStr | str,
        *,
        timeout_seconds: float = 10.0,
        max_batch_items: int = 100,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_batch_items < 1:
            raise ValueError("max_batch_items must be positive")

        token = (
            agent_token.get_secret_value() if isinstance(agent_token, SecretStr) else agent_token
        )
        if not token.strip():
            raise ValueError("agent_token must not be blank")

        self._ingest_url = validate_backend_url(ingest_url)
        self._max_batch_items = max_batch_items
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            transport=transport,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "Dont-StarveMZ-Crawling-Agent/0.1.0",
            },
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if not candidates:
            return 0

        submitted_count = 0
        for start in range(0, len(candidates), self._max_batch_items):
            batch = candidates[start : start + self._max_batch_items]
            payload = {
                "runId": run_id,
                "candidates": [
                    candidate.model_dump(mode="json", by_alias=True, exclude_none=True)
                    for candidate in batch
                ],
            }
            try:
                response = self._client.post(self._ingest_url, json=payload)
            except httpx.RequestError:
                raise BackendSubmissionError(completed_count=submitted_count) from None
            if not response.is_success:
                raise BackendSubmissionError(
                    status_code=response.status_code,
                    completed_count=submitted_count,
                )
            submitted_count += len(batch)
        return submitted_count
