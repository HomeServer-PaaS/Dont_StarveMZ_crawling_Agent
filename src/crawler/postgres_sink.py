from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from crawler.config import validate_local_postgres_url
from crawler.models import Candidate


class PostgreSQLSubmissionError(RuntimeError):
    completed_count = 0

    def __init__(self) -> None:
        super().__init__("PostgreSQL fixture persistence failed")


class PostingContent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=300)
    category: str = Field(min_length=1, max_length=100)
    summary: str = Field(min_length=1)
    body: str = Field(min_length=1)


def _require_aware_source_timestamp(value: date | datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value


_INSERT_POSTING = """
INSERT INTO crawler_posting_record (
    run_id,
    source_code,
    source_item_id,
    title,
    category,
    summary,
    body,
    source_url,
    facts,
    source_published_at,
    source_updated_at,
    collected_at,
    processed_at
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP(6)
)
ON CONFLICT (source_code, source_item_id) DO UPDATE SET
    run_id = EXCLUDED.run_id,
    title = EXCLUDED.title,
    category = EXCLUDED.category,
    summary = EXCLUDED.summary,
    body = EXCLUDED.body,
    source_url = EXCLUDED.source_url,
    facts = EXCLUDED.facts,
    source_published_at = EXCLUDED.source_published_at,
    source_updated_at = EXCLUDED.source_updated_at,
    collected_at = EXCLUDED.collected_at,
    processed_at = EXCLUDED.processed_at
RETURNING post_record_id
"""


class PostgreSQLCandidateSink:
    def __init__(self, database_url: str) -> None:
        self._database_url = validate_local_postgres_url(database_url)

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if len(run_id) > 100:
            raise ValueError("run_id must be at most 100 characters")
        if not candidates:
            return 0

        records = [self._to_record(run_id, candidate) for candidate in candidates]
        try:
            with psycopg.connect(self._database_url) as connection:
                with connection.cursor() as cursor:
                    for record in records:
                        cursor.execute(_INSERT_POSTING, record)
                        if cursor.fetchone() is None:
                            raise PostgreSQLSubmissionError()
        except psycopg.Error:
            raise PostgreSQLSubmissionError() from None

        return len(records)

    @staticmethod
    def _to_record(run_id: str, candidate: Candidate) -> tuple[object, ...]:
        raw_posting = candidate.facts.get("posting")
        if not isinstance(raw_posting, dict):
            raise ValueError("facts.posting must contain processed posting fields")

        posting = PostingContent.model_validate(raw_posting)
        source_published_at = _require_aware_source_timestamp(
            candidate.source_published_at, "source_published_at"
        )
        source_updated_at = _require_aware_source_timestamp(
            candidate.source_updated_at, "source_updated_at"
        )
        return (
            run_id,
            candidate.source_code,
            candidate.source_item_id,
            posting.title,
            posting.category,
            posting.summary,
            posting.body,
            str(candidate.source_url),
            Jsonb(candidate.facts),
            source_published_at,
            source_updated_at,
            candidate.collected_at,
        )
