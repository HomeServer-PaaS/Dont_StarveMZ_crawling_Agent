from unittest.mock import MagicMock, patch

from crawler.models import Candidate
from crawler.postgres_sink import PostgreSQLCandidateSink

_DATABASE_URL = (
    "postgresql://crawler_writer:unit-test-secret@postgres.dont-starve-mz.svc.cluster.local:5432/"
    "guljima_mz_portal"
)


def _candidate() -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": "KOREA_POLICY_NEWS",
            "sourceItemId": "test-timeout",
            "sourceUrl": "https://example.invalid/article",
            "collectedAt": "2026-12-14T00:00:00Z",
            "facts": {
                "posting": {
                    "title": "Test title",
                    "category": "Test category",
                    "summary": "Test summary",
                    "body": "Test body",
                }
            },
        }
    )


def test_postgres_sink_passes_a_bounded_connect_timeout() -> None:
    candidate = _candidate()
    cursor = MagicMock()
    cursor.fetchone.return_value = (1,)
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection

        assert PostgreSQLCandidateSink(_DATABASE_URL).submit("test-run", [candidate]) == 1

    connect.assert_called_once_with(_DATABASE_URL, connect_timeout=5)


def test_postgres_sink_updates_existing_candidate_after_conflict() -> None:
    cursor = MagicMock()
    cursor.fetchone.side_effect = [None, (1,)]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection

        assert PostgreSQLCandidateSink(_DATABASE_URL).submit("test-run", [_candidate()]) == 1

    assert cursor.execute.call_count == 2
    insert_sql, insert_record = cursor.execute.call_args_list[0].args
    update_sql, update_record = cursor.execute.call_args_list[1].args
    assert "ON CONFLICT (source_code, source_item_id) DO NOTHING" in insert_sql
    assert "WHERE source_code = %s AND source_item_id = %s" in update_sql
    assert update_record[0] == insert_record[0]
    assert update_record[-2:] == (insert_record[1], insert_record[2])


def _long_candidate() -> Candidate:
    candidate = _candidate()
    posting = candidate.facts["posting"]
    posting["title"] = "t" * 300
    posting["category"] = "c" * 100
    posting["summary"] = "s" * 800
    return candidate


def test_postgres_sink_does_not_touch_content_by_default() -> None:
    cursor = MagicMock()
    cursor.fetchone.return_value = (1,)
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        PostgreSQLCandidateSink(_DATABASE_URL).submit("test-run", [_candidate()])

    assert all("INTO content" not in call.args[0] for call in cursor.execute.call_args_list)


def test_postgres_sink_publishes_truncated_content_when_enabled() -> None:
    cursor = MagicMock()
    cursor.fetchone.return_value = (1,)
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        PostgreSQLCandidateSink(_DATABASE_URL, publish_content=True).submit(
            "test-run", [_long_candidate()]
        )

    sql, params = cursor.execute.call_args_list[1].args
    assert "INSERT INTO content" in sql
    assert "ON CONFLICT (source_code, source_item_id) DO NOTHING" in sql
    assert params[:2] == ("KOREA_POLICY_NEWS", "test-timeout")
    assert (len(params[2]), len(params[3]), len(params[4])) == (200, 50, 500)


def test_postgres_sink_updates_content_after_conflict() -> None:
    cursor = MagicMock()
    cursor.fetchone.side_effect = [(1,), None, (7,)]
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    with patch("crawler.postgres_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        PostgreSQLCandidateSink(_DATABASE_URL, publish_content=True).submit(
            "test-run", [_candidate()]
        )

    update_sql, params = cursor.execute.call_args_list[2].args
    assert "UPDATE content" in update_sql
    assert "is_published" not in update_sql
    assert params[-2:] == ("KOREA_POLICY_NEWS", "test-timeout")
