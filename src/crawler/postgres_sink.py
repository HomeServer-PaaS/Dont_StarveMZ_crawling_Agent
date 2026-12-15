from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from crawler.config import validate_postgres_url
from crawler.models import Candidate


class PostgreSQLSubmissionError(RuntimeError):
    completed_count = 0

    def __init__(self) -> None:
        super().__init__("PostgreSQL candidate persistence failed")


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
ON CONFLICT (source_code, source_item_id) DO NOTHING
RETURNING post_record_id
"""

_UPDATE_POSTING = """
UPDATE crawler_posting_record
SET run_id = %s,
    title = %s,
    category = %s,
    summary = %s,
    body = %s,
    source_url = %s,
    facts = %s,
    source_published_at = %s,
    source_updated_at = %s,
    collected_at = %s,
    processed_at = CURRENT_TIMESTAMP(6)
WHERE source_code = %s AND source_item_id = %s
RETURNING post_record_id
"""


# Test-only direct publication. The content table is narrower than the staging table.
_CONTENT_TITLE_MAX = 200
_CONTENT_CATEGORY_MAX = 50
_CONTENT_SUMMARY_MAX = 500
_CONTENT_SOURCE_URL_MAX = 500

_INSERT_CONTENT = """
INSERT INTO content (
    source_code, source_item_id, title, category, summary, body, source_url,
    is_published, approved_at, updated_at
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
)
ON CONFLICT (source_code, source_item_id) DO NOTHING
RETURNING content_id
"""

_UPDATE_CONTENT = """
UPDATE content
SET title = %s,
    category = %s,
    summary = %s,
    body = %s,
    source_url = %s,
    updated_at = CURRENT_TIMESTAMP
WHERE source_code = %s AND source_item_id = %s
RETURNING content_id
"""


class PostgreSQLCandidateSink:
    def __init__(self, database_url: str, *, publish_content: bool = False) -> None:
        self._database_url = validate_postgres_url(database_url)
        self._publish_content = publish_content

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if len(run_id) > 100:
            raise ValueError("run_id must be at most 100 characters")
        if not candidates:
            return 0

        records = [self._to_record(run_id, candidate) for candidate in candidates]
        try:
            with psycopg.connect(self._database_url, connect_timeout=5) as connection:
                with connection.cursor() as cursor:
                    for record in records:
                        cursor.execute(_INSERT_POSTING, record)
                        if cursor.fetchone() is None:
                            update_record = (record[0], *record[3:], record[1], record[2])
                            cursor.execute(_UPDATE_POSTING, update_record)
                            if cursor.fetchone() is None:
                                raise PostgreSQLSubmissionError()
                        if self._publish_content:
                            self._publish(cursor, record)
        except psycopg.Error:
            raise PostgreSQLSubmissionError() from None

        return len(records)

    @staticmethod
    def _publish(cursor: psycopg.Cursor, record: tuple[object, ...]) -> None:
        source_code, source_item_id, title, category, summary, body, source_url = record[1:8]
        source_url = source_url if len(str(source_url)) <= _CONTENT_SOURCE_URL_MAX else None
        fields = (
            str(title)[:_CONTENT_TITLE_MAX],
            str(category)[:_CONTENT_CATEGORY_MAX],
            str(summary)[:_CONTENT_SUMMARY_MAX],
            body,
            source_url,
        )
        cursor.execute(_INSERT_CONTENT, (source_code, source_item_id, *fields))
        if cursor.fetchone() is None:
            cursor.execute(_UPDATE_CONTENT, (*fields, source_code, source_item_id))
            if cursor.fetchone() is None:
                raise PostgreSQLSubmissionError()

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


class DirectContentSink:
    def __init__(self, database_url: str) -> None:
        self._database_url = validate_postgres_url(database_url)

    def existing_keys(self, source_codes: list[str]) -> set[tuple[str, str]]:
        if not source_codes:
            return set()
        try:
            with psycopg.connect(self._database_url, connect_timeout=5) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT source_code, source_item_id FROM content "
                        "WHERE source_code = ANY(%s)",
                        (list(set(source_codes)),),
                    )
                    return set(cursor.fetchall())
        except psycopg.Error:
            raise PostgreSQLSubmissionError() from None

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        if not run_id.strip():
            raise ValueError("run_id must not be blank")
        if len(candidates) > 3:
            raise ValueError("At most three new posts can be submitted per run")
        records = [PostgreSQLCandidateSink._to_record(run_id, item) for item in candidates]
        try:
            with psycopg.connect(self._database_url, connect_timeout=5) as connection:
                with connection.cursor() as cursor:
                    for record in records:
                        PostgreSQLCandidateSink._publish(cursor, record)
        except psycopg.Error:
            raise PostgreSQLSubmissionError() from None
        return len(records)
