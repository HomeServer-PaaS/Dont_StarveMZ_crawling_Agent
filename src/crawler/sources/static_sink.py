from __future__ import annotations

from collections.abc import Sequence

import psycopg
from psycopg.types.json import Jsonb

from crawler.config import validate_postgres_url
from crawler.models import Candidate
from crawler.postgres_sink import PostgreSQLSubmissionError, PostingContent

_INSERT = """
INSERT INTO content (
    source_code, source_item_id, title, category, summary, body, details, source_url,
    is_published, approved_at, updated_at
) VALUES (
    %s, %s, %s, %s, %s, %s, %s, %s, TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
)
ON CONFLICT (source_code, source_item_id) DO NOTHING
"""


class DetailsContentSink:
    """Insert-only sink: new posts are published with details, existing rows are never touched."""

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
        rows = []
        for item in candidates:
            posting = PostingContent.model_validate(item.facts.get("posting"))
            details = item.facts.get("details")
            if not isinstance(details, dict) or details.get("schemaVersion") != 1:
                raise ValueError("facts.details must be a version 1 object")
            url = str(item.source_url)
            rows.append(
                (
                    item.source_code,
                    item.source_item_id,
                    posting.title[:200],
                    posting.category[:50],
                    posting.summary[:500],
                    posting.body,
                    Jsonb(details),
                    url if len(url) <= 500 else None,
                )
            )
        try:
            with psycopg.connect(self._database_url, connect_timeout=5) as connection:
                with connection.cursor() as cursor:
                    for row in rows:
                        cursor.execute(_INSERT, row)
        except psycopg.Error:
            raise PostgreSQLSubmissionError() from None
        return len(rows)
