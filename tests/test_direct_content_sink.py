from unittest.mock import MagicMock, patch

import pytest

from crawler.models import Candidate
from crawler.postgres_sink import DirectContentSink

_URL = "postgresql://test:unit-secret@127.0.0.1/test"


def _candidate(item_id: str) -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": "BANKSALAD",
            "sourceItemId": item_id,
            "sourceUrl": "https://www.banksalad.com/articles/test",
            "collectedAt": "2026-12-15T00:00:00Z",
            "facts": {
                "posting": {
                    "title": "청년 지원",
                    "category": "청년지원",
                    "summary": "지원 안내",
                    "body": "출처 링크",
                }
            },
        }
    )


def _db():
    cursor = MagicMock()
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    return cursor, connection


def test_existing_keys_queries_only_content_source_keys() -> None:
    cursor, connection = _db()
    cursor.fetchall.return_value = [("BANKSALAD", "119")]
    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        result = DirectContentSink(_URL).existing_keys(["BANKSALAD"])
    assert result == {("BANKSALAD", "119")}
    sql, params = cursor.execute.call_args.args
    assert "FROM content" in sql
    assert "crawler_posting_record" not in sql
    assert params == (["BANKSALAD"],)


def test_direct_sink_publishes_without_staging() -> None:
    cursor, connection = _db()
    cursor.fetchone.return_value = (12,)
    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        assert DirectContentSink(_URL).submit("test", [_candidate("119")]) == 1
    assert cursor.execute.call_count == 1
    assert "INSERT INTO content" in cursor.execute.call_args.args[0]
    assert "crawler_posting_record" not in cursor.execute.call_args.args[0]


def test_direct_sink_rejects_more_than_three() -> None:
    with pytest.raises(ValueError, match="At most three"):
        DirectContentSink(_URL).submit("test", [_candidate(str(i)) for i in range(4)])
