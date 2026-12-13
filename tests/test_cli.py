from __future__ import annotations

import json
from pathlib import Path

import pytest

from crawler.__main__ import main
from crawler.models import Candidate
from crawler.sources.korea_policy_news import ARTICLE_URL, SOURCE_CODE


def _korea_candidate() -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": SOURCE_CODE,
            "sourceItemId": "148970791",
            "sourceUrl": ARTICLE_URL,
            "collectedAt": "2026-12-12T00:00:00Z",
            "facts": {
                "policyTargetYear": 2027,
                "posting": {
                    "title": "Youth policy plan",
                    "category": "YOUTH_POLICY_PLAN",
                    "summary": "A source-attributed summary.",
                    "body": "A source-attributed planned-policy article.",
                },
            },
        }
    )


def test_fixture_dry_run_prints_counts_without_backend_configuration(capsys) -> None:
    fixture = Path(__file__).parent / "fixtures" / "dry-run-candidates.json"

    exit_code = main(["--dry-run", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["status"] == "succeeded"
    assert output["candidate_count"] == 1
    assert output["submitted_count"] == 0


def test_fixture_requires_an_explicit_dry_run_or_save_mode() -> None:
    fixture = Path(__file__).parent / "fixtures" / "dry-run-candidates.json"

    with pytest.raises(SystemExit) as error:
        main(["--fixture", str(fixture)])

    assert error.value.code == 2


def test_save_fixture_requires_a_fixture_file() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--save-fixture"])

    assert error.value.code == 2


def test_save_fixture_requires_postgres_configuration(monkeypatch, capsys) -> None:
    fixture = Path(__file__).parent / "fixtures" / "postgres-postings.json"
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)

    exit_code = main(["--save-fixture", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert output["status"] == "configuration_error"
    assert output["error"] == "POSTGRES_DATABASE_URL is required for PostgreSQL persistence"


def test_save_fixture_rejects_remote_database_url_before_connecting(monkeypatch, capsys) -> None:
    fixture = Path(__file__).parent / "fixtures" / "postgres-postings.json"
    monkeypatch.setenv(
        "POSTGRES_DATABASE_URL",
        "postgresql://portal_app:private-password@db.example/guljima_mz_portal",
    )

    def reject_database_access(*_args, **_kwargs):
        raise AssertionError("remote database URLs must be rejected before connecting")

    monkeypatch.setattr("crawler.postgres_sink.psycopg.connect", reject_database_access)
    exit_code = main(["--save-fixture", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert output["status"] == "configuration_error"
    assert "private-password" not in json.dumps(output)
    assert "db.example" not in json.dumps(output)


def test_save_fixture_rejects_missing_posting_fields_before_database_access(
    monkeypatch, tmp_path, capsys
) -> None:
    fixture = tmp_path / "invalid-posting.json"
    fixture.write_text(
        json.dumps(
            [
                {
                    "sourceCode": "DRY_RUN_FIXTURE",
                    "sourceItemId": "invalid-posting-001",
                    "sourceUrl": "https://example.invalid/fixture/invalid",
                    "collectedAt": "2026-12-11T00:00:00Z",
                    "facts": {"benefitType": "FIXTURE_ONLY"},
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "POSTGRES_DATABASE_URL",
        "postgresql://portal_app:local-password@127.0.0.1/guljima_mz_portal",
    )

    def reject_database_access(*_args, **_kwargs):
        raise AssertionError("invalid fixture must be rejected before connecting")

    monkeypatch.setattr("crawler.postgres_sink.psycopg.connect", reject_database_access)
    exit_code = main(["--save-fixture", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert output["status"] == "failed"
    assert output["sources"][0]["error_type"] == "ValueError"
    assert output["submitted_count"] == 0


def test_save_fixture_rejects_timezone_naive_source_timestamp_before_connecting(
    monkeypatch, tmp_path, capsys
) -> None:
    fixture_source = Path(__file__).parent / "fixtures" / "postgres-postings.json"
    candidates = json.loads(fixture_source.read_text(encoding="utf-8"))
    candidates[0]["sourcePublishedAt"] = "2026-01-01"
    fixture = tmp_path / "timezone-naive-posting.json"
    fixture.write_text(json.dumps(candidates), encoding="utf-8")
    monkeypatch.setenv(
        "POSTGRES_DATABASE_URL",
        "postgresql://portal_app:local-password@127.0.0.1/guljima_mz_portal",
    )

    def reject_database_access(*_args, **_kwargs):
        raise AssertionError("timezone-naive source timestamps must fail before connecting")

    monkeypatch.setattr("crawler.postgres_sink.psycopg.connect", reject_database_access)
    exit_code = main(["--save-fixture", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert output["status"] == "failed"
    assert output["sources"][0]["error_type"] == "ValueError"
    assert output["submitted_count"] == 0


def test_cli_without_verified_sources_fails_closed(capsys) -> None:
    exit_code = main(["--dry-run"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert output["status"] == "no_sources"


def test_page_source_requires_an_explicit_dry_run_or_local_save() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--source", "korea-policy-news"])

    assert error.value.code == 2


def test_local_save_requires_a_page_source() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--save-local"])

    assert error.value.code == 2


def test_page_source_dry_run_needs_no_database_configuration(monkeypatch, capsys) -> None:
    candidate = _korea_candidate()
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)
    monkeypatch.delenv("BACKEND_INGEST_URL", raising=False)
    monkeypatch.delenv("BACKEND_AGENT_TOKEN", raising=False)
    monkeypatch.setattr("crawler.__main__.KoreaPolicyNewsSource.fetch", lambda _self: [candidate])

    exit_code = main(["--dry-run", "--source", "korea-policy-news"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["status"] == "succeeded"
    assert output["candidate_count"] == 1
    assert output["submitted_count"] == 0


def test_page_source_local_save_uses_local_sink(monkeypatch, capsys) -> None:
    candidate = _korea_candidate()
    monkeypatch.setenv(
        "POSTGRES_DATABASE_URL",
        "postgresql://portal_app:local-password@127.0.0.1/guljima_mz_portal",
    )
    monkeypatch.delenv("BACKEND_INGEST_URL", raising=False)
    monkeypatch.delenv("BACKEND_AGENT_TOKEN", raising=False)
    monkeypatch.setattr("crawler.__main__.KoreaPolicyNewsSource.fetch", lambda _self: [candidate])

    class FakeSink:
        def __init__(self, database_url: str, *, publish_content: bool = False) -> None:
            assert "127.0.0.1" in database_url

        def submit(self, _run_id: str, candidates) -> int:
            return len(candidates)

    monkeypatch.setattr("crawler.__main__.PostgreSQLCandidateSink", FakeSink)

    exit_code = main(["--save-local", "--source", "korea-policy-news"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["status"] == "succeeded"
    assert output["candidate_count"] == 1
    assert output["submitted_count"] == 1


def test_page_source_cannot_be_combined_with_fixture() -> None:
    fixture = Path(__file__).parent / "fixtures" / "dry-run-candidates.json"

    with pytest.raises(SystemExit) as error:
        main(["--dry-run", "--fixture", str(fixture), "--source", "korea-policy-news"])

    assert error.value.code == 2


def test_every_six_hours_requires_local_save() -> None:
    with pytest.raises(SystemExit) as error:
        main(["--every-six-hours", "--source", "korea-policy-news", "--dry-run"])

    assert error.value.code == 2


def test_scheduled_source_runs_immediately_then_waits_six_hours(monkeypatch, capsys) -> None:
    candidate = _korea_candidate()
    fetch_calls = 0
    sleep_intervals: list[float] = []
    monkeypatch.setenv(
        "POSTGRES_DATABASE_URL",
        "postgresql://portal_app:local-password@127.0.0.1/guljima_mz_portal",
    )
    monkeypatch.delenv("BACKEND_INGEST_URL", raising=False)
    monkeypatch.delenv("BACKEND_AGENT_TOKEN", raising=False)

    def fetch_once(_self):
        nonlocal fetch_calls
        fetch_calls += 1
        return [candidate]

    def stop_after_first_sleep(seconds: float) -> None:
        sleep_intervals.append(seconds)
        raise KeyboardInterrupt

    class FakeSink:
        def __init__(self, _database_url: str, *, publish_content: bool = False) -> None:
            pass

        def submit(self, _run_id: str, candidates) -> int:
            return len(candidates)

    monkeypatch.setattr("crawler.__main__.KoreaPolicyNewsSource.fetch", fetch_once)
    monkeypatch.setattr("crawler.__main__.PostgreSQLCandidateSink", FakeSink)
    monkeypatch.setattr("crawler.__main__.time.sleep", stop_after_first_sleep)

    exit_code = main(["--save-local", "--source", "korea-policy-news", "--every-six-hours"])

    outputs = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert exit_code == 130
    assert fetch_calls == 1
    assert sleep_intervals == [6 * 60 * 60]
    assert len(outputs) == 1
    assert outputs[0]["status"] == "succeeded"
    assert outputs[0]["submitted_count"] == 1
