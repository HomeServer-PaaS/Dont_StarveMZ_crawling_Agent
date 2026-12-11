from __future__ import annotations

import json
from pathlib import Path

import pytest

from crawler.__main__ import main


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
    assert output["error"] == "POSTGRES_DATABASE_URL is required for fixture persistence"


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
