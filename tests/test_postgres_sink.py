from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg.rows import dict_row

from crawler.__main__ import main
from crawler.config import validate_postgres_url

_TEST_DATABASE_URL = os.environ.get("CRAWLER_TEST_DATABASE_URL", "").strip()
_CRAWLER_DATABASE_URL = os.environ.get("CRAWLER_TEST_CRAWLER_DATABASE_URL", "").strip()
_FIXTURE = Path(__file__).parent / "fixtures" / "postgres-postings.json"
_SOURCE_CODE = "DRY_RUN_FIXTURE"
_ITEM_IDS = ("fixture-001", "fixture-002")


def _validate_local_test_url(database_url: str) -> str:
    validate_postgres_url(database_url)
    if urlsplit(database_url).hostname not in {"127.0.0.1", "::1"}:
        raise ValueError("PostgreSQL integration test URLs must use a loopback IP")
    return database_url


pytestmark = pytest.mark.skipif(
    not _TEST_DATABASE_URL or not _CRAWLER_DATABASE_URL,
    reason=(
        "set CRAWLER_TEST_DATABASE_URL and CRAWLER_TEST_CRAWLER_DATABASE_URL to "
        "explicitly local PostgreSQL test databases/roles"
    ),
)


def _save_fixture(monkeypatch, capsys) -> dict[str, Any]:
    monkeypatch.setenv("POSTGRES_DATABASE_URL", _CRAWLER_DATABASE_URL)
    exit_code = main(["--save-fixture", "--fixture", str(_FIXTURE)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["status"] == "succeeded"
    assert output["candidate_count"] == len(_ITEM_IDS)
    assert output["submitted_count"] == len(_ITEM_IDS)
    return output


def _load_records() -> list[dict[str, Any]]:
    with psycopg.connect(_TEST_DATABASE_URL, row_factory=dict_row) as connection:
        return connection.execute(
            """
            SELECT post_record_id, run_id, source_item_id, title, category,
                   summary, body, source_url, facts, raw_payload,
                   source_published_at, source_updated_at, collected_at,
                   processed_at, review_status
            FROM crawler_posting_record
            WHERE source_code = %s AND source_item_id = ANY(%s)
            ORDER BY source_item_id
            """,
            (_SOURCE_CODE, list(_ITEM_IDS)),
        ).fetchall()


def test_cli_persists_and_upserts_local_fixture(monkeypatch, capsys) -> None:
    _validate_local_test_url(_TEST_DATABASE_URL)
    _validate_local_test_url(_CRAWLER_DATABASE_URL)

    first_run = _save_fixture(monkeypatch, capsys)
    first_records = _load_records()

    assert [record["source_item_id"] for record in first_records] == list(_ITEM_IDS)
    first_by_id = {record["source_item_id"]: record for record in first_records}
    first_id = first_by_id["fixture-001"]["post_record_id"]
    assert first_by_id["fixture-001"]["run_id"] == first_run["run_id"]
    assert first_by_id["fixture-001"]["title"] == "Synthetic fixture posting 001"
    assert first_by_id["fixture-001"]["category"] == "LOCAL_TEST"
    published_at = first_by_id["fixture-001"]["source_published_at"]
    assert published_at.isoformat() == "2026-01-01T00:00:00+00:00"
    assert first_by_id["fixture-001"]["source_url"] == "https://example.invalid/fixture/001"
    assert first_by_id["fixture-001"]["facts"]["benefitType"] == "FIXTURE_ONLY"
    assert first_by_id["fixture-001"]["raw_payload"] is None
    assert first_by_id["fixture-002"]["source_published_at"] is None
    assert first_by_id["fixture-002"]["source_updated_at"] is None

    with psycopg.connect(_TEST_DATABASE_URL) as connection:
        connection.execute(
            """
            UPDATE crawler_posting_record
            SET review_status = 'APPROVED'
            WHERE source_code = %s AND source_item_id = %s
            """,
            (_SOURCE_CODE, "fixture-001"),
        )

    try:
        second_run = _save_fixture(monkeypatch, capsys)
        second_records = _load_records()
        second_by_id = {record["source_item_id"]: record for record in second_records}

        assert len(second_records) == len(_ITEM_IDS)
        assert second_by_id["fixture-001"]["post_record_id"] == first_id
        assert second_by_id["fixture-001"]["run_id"] == second_run["run_id"]
        assert second_run["run_id"] != first_run["run_id"]
        assert second_by_id["fixture-001"]["review_status"] == "APPROVED"
    finally:
        with psycopg.connect(_TEST_DATABASE_URL) as connection:
            connection.execute(
                """
                UPDATE crawler_posting_record
                SET review_status = 'PENDING'
                WHERE source_code = %s AND source_item_id = %s
                """,
                (_SOURCE_CODE, "fixture-001"),
            )
