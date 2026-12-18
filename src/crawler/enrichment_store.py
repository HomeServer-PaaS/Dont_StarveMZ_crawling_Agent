from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from crawler.config import validate_postgres_url
from crawler.enrichment_models import ContentDetails
from crawler.sources.private_sites import Listing


@dataclass(frozen=True)
class PageState:
    page_hash: str | None
    pending_item_ids: tuple[str, ...]


@dataclass(frozen=True)
class ItemState:
    source_code: str
    source_item_id: str
    source_title: str | None
    canonical_url: str | None
    content_id: int | None
    source_updated_at: datetime | None
    normalized_content_hash: str | None
    evaluated_content_hash: str | None
    last_ai_status: str
    retry_count: int
    last_checked_at: datetime | None
    content_snapshot: dict[str, Any]


class ExistingContentWithoutSnapshot(RuntimeError):
    pass


def _json_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _public_snapshot(
    *,
    title: str,
    category: str,
    summary: str,
    body: str,
    source_url: str | None,
    details: ContentDetails,
) -> dict[str, Any]:
    return {
        "title": title,
        "category": category,
        "summary": summary,
        "body": body,
        "details": details.model_dump(mode="json", by_alias=True),
        "source_url": source_url,
    }


class PostgreSQLEnrichmentStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = validate_postgres_url(database_url)

    def ensure_ready(self) -> None:
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

    def page_state(self, source_code: str, page_url: str) -> PageState | None:
        with psycopg.connect(
            self._database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT normalized_page_hash, pending_item_ids
                    FROM crawler_source_page_state
                    WHERE source_code = %s AND page_url = %s
                    """,
                    (source_code, page_url),
                )
                row = cursor.fetchone()
        if row is None:
            return None
        return PageState(row["normalized_page_hash"], tuple(row["pending_item_ids"] or []))

    def item_states(
        self, source_code: str, item_ids: list[str] | None = None
    ) -> dict[str, ItemState]:
        if item_ids is not None and not item_ids:
            return {}
        query = """
            SELECT source_code, source_item_id, source_title, canonical_url, content_id,
                   source_updated_at, normalized_content_hash,
                   evaluated_content_hash, last_ai_status, retry_count,
                   last_checked_at, content_snapshot
            FROM crawler_source_item_state
            WHERE source_code = %s
        """
        params: tuple[object, ...] = (source_code,)
        if item_ids is not None:
            query += " AND source_item_id = ANY(%s)"
            params += (item_ids,)
        with psycopg.connect(
            self._database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                rows = cursor.fetchall()
        return {
            row["source_item_id"]: ItemState(
                source_code=row["source_code"],
                source_item_id=row["source_item_id"],
                source_title=row["source_title"],
                canonical_url=row["canonical_url"],
                content_id=row["content_id"],
                source_updated_at=row["source_updated_at"],
                normalized_content_hash=row["normalized_content_hash"],
                evaluated_content_hash=row["evaluated_content_hash"],
                last_ai_status=row["last_ai_status"],
                retry_count=row["retry_count"],
                last_checked_at=row["last_checked_at"],
                content_snapshot=row["content_snapshot"],
            )
            for row in rows
        }

    def queue_candidates(
        self, source_code: str, page_url: str, page_hash: str, item_ids: list[str]
    ) -> list[str]:
        with psycopg.connect(
            self._database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT pending_item_ids
                    FROM crawler_source_page_state
                    WHERE source_code = %s AND page_url = %s
                    FOR UPDATE
                    """,
                    (source_code, page_url),
                )
                row = cursor.fetchone()
                pending = list(row["pending_item_ids"] or []) if row is not None else []
                for item_id in item_ids:
                    if item_id not in pending:
                        pending.append(item_id)
                cursor.execute(
                    """
                    INSERT INTO crawler_source_page_state (
                        source_code, page_url, normalized_page_hash, last_checked_at,
                        selection_status, pending_item_ids, updated_at
                    ) VALUES (%s, %s, %s, CURRENT_TIMESTAMP, 'PENDING', %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (source_code, page_url) DO UPDATE
                    SET normalized_page_hash = EXCLUDED.normalized_page_hash,
                        last_checked_at = CURRENT_TIMESTAMP,
                        selection_status = 'PENDING',
                        pending_item_ids = EXCLUDED.pending_item_ids,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (source_code, page_url, page_hash, Jsonb(pending)),
                )
        return pending

    def stage_candidates(self, items: list[Listing]) -> None:
        if not items:
            return
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                for item in items:
                    cursor.execute(
                        """
                        INSERT INTO crawler_source_item_state (
                            source_code, source_item_id, source_title, canonical_url,
                            source_updated_at, last_ai_status, retry_count, last_seen_at,
                            last_checked_at, content_snapshot, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, 'PENDING_DETAIL', 0,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '{}'::jsonb,
                            CURRENT_TIMESTAMP
                        )
                        ON CONFLICT (source_code, source_item_id) DO UPDATE
                        SET source_title = EXCLUDED.source_title,
                            canonical_url = EXCLUDED.canonical_url,
                            source_updated_at = COALESCE(EXCLUDED.source_updated_at,
                                                         crawler_source_item_state.source_updated_at),
                            last_ai_status = 'PENDING_DETAIL',
                            last_seen_at = CURRENT_TIMESTAMP,
                            last_checked_at = CURRENT_TIMESTAMP,
                            last_error_code = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (
                            item.source_code,
                            item.item_id,
                            item.title,
                            item.url,
                            _parse_source_time(item.updated_at),
                        ),
                    )

    def resolve_candidate(self, source_code: str, page_url: str, item_id: str) -> None:
        with psycopg.connect(
            self._database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT pending_item_ids
                    FROM crawler_source_page_state
                    WHERE source_code = %s AND page_url = %s
                    FOR UPDATE
                    """,
                    (source_code, page_url),
                )
                row = cursor.fetchone()
                if row is None:
                    return
                pending = [value for value in (row["pending_item_ids"] or []) if value != item_id]
                cursor.execute(
                    """
                    UPDATE crawler_source_page_state
                    SET pending_item_ids = %s, last_checked_at = CURRENT_TIMESTAMP,
                        selection_status = CASE
                            WHEN %s = '[]'::jsonb THEN 'COMPLETE'
                            ELSE 'PENDING'
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE source_code = %s AND page_url = %s
                    """,
                    (Jsonb(pending), Jsonb(pending), source_code, page_url),
                )

    def mark_list_rejected(self, item: Listing, *, existing_content: bool) -> None:
        updated_at = _parse_source_time(item.updated_at)
        status = "LIST_REJECTED_EXISTING_REVIEW" if existing_content else "LIST_REJECTED"
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO crawler_source_item_state (
                        source_code, source_item_id, source_title, canonical_url, source_updated_at,
                        last_ai_status, retry_count, last_seen_at, last_checked_at,
                        content_snapshot, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, 0,
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '{}'::jsonb, CURRENT_TIMESTAMP)
                    ON CONFLICT (source_code, source_item_id) DO UPDATE
                    SET source_title = EXCLUDED.source_title,
                        canonical_url = EXCLUDED.canonical_url,
                        source_updated_at = COALESCE(EXCLUDED.source_updated_at,
                                                     crawler_source_item_state.source_updated_at),
                        last_ai_status = EXCLUDED.last_ai_status,
                        retry_count = 0,
                        last_seen_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (item.source_code, item.item_id, item.title, item.url, updated_at, status),
                )

    def mark_unchanged(self, item: Listing) -> None:
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE crawler_source_item_state
                    SET source_title = %s,
                        canonical_url = %s,
                        last_seen_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP,
                        source_updated_at = COALESCE(%s, source_updated_at),
                        last_ai_status = CASE
                            WHEN last_ai_status IN (
                                'IRRELEVANT_EXISTING_REVIEW',
                                'INSUFFICIENT_FACTS_EXISTING_REVIEW',
                                'LIST_REJECTED_EXISTING_REVIEW'
                            ) THEN last_ai_status
                            ELSE 'UNCHANGED'
                        END,
                        retry_count = 0,
                        last_error_code = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE source_code = %s AND source_item_id = %s
                    """,
                    (
                        item.title,
                        item.url,
                        _parse_source_time(item.updated_at),
                        item.source_code,
                        item.item_id,
                    ),
                )

    def record_evaluation(self, item: Listing, content_hash: str, status: str) -> None:
        updated_at = _parse_source_time(item.updated_at)
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO crawler_source_item_state (
                        source_code, source_item_id, source_title, canonical_url, source_updated_at,
                        normalized_content_hash, evaluated_content_hash, last_ai_status,
                        retry_count, last_seen_at, last_checked_at, content_snapshot,
                        updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0,
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '{}'::jsonb, CURRENT_TIMESTAMP)
                    ON CONFLICT (source_code, source_item_id) DO UPDATE
                    SET source_title = EXCLUDED.source_title,
                        canonical_url = EXCLUDED.canonical_url,
                        source_updated_at = COALESCE(EXCLUDED.source_updated_at,
                                                     crawler_source_item_state.source_updated_at),
                        normalized_content_hash = EXCLUDED.normalized_content_hash,
                        evaluated_content_hash = EXCLUDED.evaluated_content_hash,
                        last_ai_status = EXCLUDED.last_ai_status,
                        retry_count = 0,
                        last_seen_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP,
                        last_error_code = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        item.source_code,
                        item.item_id,
                        item.title,
                        item.url,
                        updated_at,
                        content_hash,
                        content_hash,
                        status,
                    ),
                )

    def mark_pending_publish(self, item: Listing, content_hash: str) -> None:
        updated_at = _parse_source_time(item.updated_at)
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO crawler_source_item_state (
                        source_code, source_item_id, source_title, canonical_url, source_updated_at,
                        normalized_content_hash, last_ai_status, retry_count, last_seen_at,
                        last_checked_at, content_snapshot, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'PENDING_PUBLISH', 0,
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '{}'::jsonb, CURRENT_TIMESTAMP)
                    ON CONFLICT (source_code, source_item_id) DO UPDATE
                    SET source_title = EXCLUDED.source_title,
                        canonical_url = EXCLUDED.canonical_url,
                        source_updated_at = COALESCE(EXCLUDED.source_updated_at,
                                                     crawler_source_item_state.source_updated_at),
                        normalized_content_hash = EXCLUDED.normalized_content_hash,
                        last_ai_status = 'PENDING_PUBLISH',
                        last_seen_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP,
                        last_error_code = NULL,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        item.source_code,
                        item.item_id,
                        item.title,
                        item.url,
                        updated_at,
                        content_hash,
                    ),
                )

    def record_failure(self, item: Listing, error_code: str) -> None:
        updated_at = _parse_source_time(item.updated_at)
        with psycopg.connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO crawler_source_item_state (
                        source_code, source_item_id, source_title, canonical_url, source_updated_at,
                        last_ai_status, retry_count, last_seen_at, last_checked_at,
                        content_snapshot, last_error_code, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, 'RETRY', 1,
                        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '{}'::jsonb, %s,
                        CURRENT_TIMESTAMP
                    )
                    ON CONFLICT (source_code, source_item_id) DO UPDATE
                    SET source_title = EXCLUDED.source_title,
                        canonical_url = EXCLUDED.canonical_url,
                        source_updated_at = COALESCE(EXCLUDED.source_updated_at,
                                                     crawler_source_item_state.source_updated_at),
                        last_ai_status = 'RETRY',
                        retry_count = crawler_source_item_state.retry_count + 1,
                        last_seen_at = CURRENT_TIMESTAMP,
                        last_checked_at = CURRENT_TIMESTAMP,
                        last_error_code = EXCLUDED.last_error_code,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        item.source_code,
                        item.item_id,
                        item.title,
                        item.url,
                        updated_at,
                        error_code[:100],
                    ),
                )

    def save_content(
        self,
        item: Listing,
        source_hash: str,
        title: str,
        category: str,
        summary: str,
        body: str,
        details: ContentDetails,
    ) -> str:
        updated_at = _parse_source_time(item.updated_at)
        details_json = details.model_dump(mode="json", by_alias=True)
        source_url = item.url if len(item.url) <= 500 else None
        new_snapshot = _public_snapshot(title, category, summary, body, source_url, details_json)
        new_public_hash = _json_hash(new_snapshot)
        details_value = Jsonb(details_json)
        snapshot_value = Jsonb(new_snapshot)
        outcome = "PUBLISHED"

        with psycopg.connect(
            self._database_url, connect_timeout=5, row_factory=dict_row
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT content_id, content_snapshot
                    FROM crawler_source_item_state
                    WHERE source_code = %s AND source_item_id = %s
                    FOR UPDATE
                    """,
                    (item.source_code, item.item_id),
                )
                state = cursor.fetchone()

                if state is not None and state["content_id"] is not None:
                    content_id = state["content_id"]
                    previous_snapshot = state["content_snapshot"] or {}
                    if previous_snapshot != new_snapshot:
                        previous_hash = _json_hash(previous_snapshot) if previous_snapshot else None
                        cursor.execute(
                            """
                            INSERT INTO crawler_content_revision (
                                source_code, source_item_id, content_id,
                                source_content_hash, previous_public_hash, new_public_hash,
                                previous_content_snapshot, new_content_snapshot
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                item.source_code,
                                item.item_id,
                                content_id,
                                source_hash,
                                previous_hash,
                                new_public_hash,
                                Jsonb(previous_snapshot),
                                snapshot_value,
                            ),
                        )
                        cursor.execute(
                            """
                            UPDATE content
                            SET title = %s, category = %s, summary = %s, body = %s,
                                details = %s, source_url = %s, updated_at = CURRENT_TIMESTAMP
                            WHERE content_id = %s AND source_code = %s AND source_item_id = %s
                            RETURNING content_id
                            """,
                            (
                                title[:200],
                                category[:50],
                                summary[:500],
                                body,
                                details_value,
                                source_url,
                                content_id,
                                item.source_code,
                                item.item_id,
                            ),
                        )
                        if cursor.fetchone() is None:
                            raise ExistingContentWithoutSnapshot("Tracked content row is missing")
                        outcome = "UPDATED"
                    else:
                        outcome = "UNCHANGED"
                    cursor.execute(
                        """
                        UPDATE crawler_source_item_state
                        SET source_title = %s, canonical_url = %s,
                            source_updated_at = COALESCE(%s, source_updated_at),
                            normalized_content_hash = %s, evaluated_content_hash = %s,
                            last_ai_status = %s, retry_count = 0,
                            last_seen_at = CURRENT_TIMESTAMP, last_checked_at = CURRENT_TIMESTAMP,
                            content_snapshot = %s, last_error_code = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE source_code = %s AND source_item_id = %s
                        """,
                        (
                            item.title,
                            item.url,
                            updated_at,
                            source_hash,
                            source_hash,
                            outcome,
                            snapshot_value,
                            item.source_code,
                            item.item_id,
                        ),
                    )
                    return outcome

                cursor.execute(
                    """
                    INSERT INTO content (
                        source_code, source_item_id, title, category, summary, body,
                        details, source_url, is_published, approved_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,
                              TRUE, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT (source_code, source_item_id) DO NOTHING
                    RETURNING content_id
                    """,
                    (
                        item.source_code,
                        item.item_id,
                        title[:200],
                        category[:50],
                        summary[:500],
                        body,
                        details_value,
                        source_url,
                    ),
                )
                inserted = cursor.fetchone()
                if inserted is None:
                    raise ExistingContentWithoutSnapshot(
                        "Public content exists without an enrichment state snapshot"
                    )
                content_id = inserted["content_id"]
                if state is None:
                    cursor.execute(
                        """
                        INSERT INTO crawler_source_item_state (
                            source_code, source_item_id, source_title, canonical_url, content_id,
                            source_updated_at, normalized_content_hash, evaluated_content_hash,
                            last_ai_status, retry_count, last_seen_at, last_checked_at,
                            content_snapshot, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'PUBLISHED', 0,
                                  CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, %s, CURRENT_TIMESTAMP)
                        """,
                        (
                            item.source_code,
                            item.item_id,
                            item.title,
                            item.url,
                            content_id,
                            updated_at,
                            source_hash,
                            source_hash,
                            snapshot_value,
                        ),
                    )
                else:
                    cursor.execute(
                        """
                        UPDATE crawler_source_item_state
                        SET source_title = %s, canonical_url = %s, content_id = %s,
                            source_updated_at = COALESCE(%s, source_updated_at),
                            normalized_content_hash = %s, evaluated_content_hash = %s,
                            last_ai_status = 'PUBLISHED', retry_count = 0,
                            last_seen_at = CURRENT_TIMESTAMP, last_checked_at = CURRENT_TIMESTAMP,
                            content_snapshot = %s, last_error_code = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE source_code = %s AND source_item_id = %s
                        """,
                        (
                            item.title,
                            item.url,
                            content_id,
                            updated_at,
                            source_hash,
                            source_hash,
                            snapshot_value,
                            item.source_code,
                            item.item_id,
                        ),
                    )
                return "PUBLISHED"


def _parse_source_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _public_snapshot(
    title: str,
    category: str,
    summary: str,
    body: str,
    source_url: str | None,
    details: dict[str, Any],
) -> dict[str, Any]:
    return {
        "title": title[:200],
        "category": category[:50],
        "summary": summary[:500],
        "body": body,
        "details": details,
        "source_url": source_url,
    }
