import json

from crawler.__main__ import main


def test_private_dry_run_avoids_database(monkeypatch, capsys) -> None:
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)

    def fake_collect(sink):
        assert sink.existing_keys(["BANKSALAD"]) == set()
        return 4, 2

    monkeypatch.setattr("crawler.__main__.collect", fake_collect)
    assert main(["--dry-run", "--source", "private-sites"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["candidate_count"] == 4
    assert output["submitted_count"] == 0
    assert output["dry_run"] is True


def test_private_save_requires_database(monkeypatch, capsys) -> None:
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)
    assert main(["--save-local", "--source", "private-sites"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "configuration_error"


def test_ai_mode_is_fail_closed_before_network_or_database(monkeypatch, capsys) -> None:
    monkeypatch.delenv("CRAWLER_AI_EXTRACTION_ENABLED", raising=False)
    monkeypatch.delenv("CRAWLER_AI_PUBLISH_ENABLED", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("disabled AI mode must not access network or database")

    monkeypatch.setattr("crawler.__main__.PostgreSQLEnrichmentStore", unexpected)
    monkeypatch.setattr("crawler.__main__.httpx.Client", unexpected)

    assert main(["--ai-enrich", "--source", "private-sites"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "configuration_error"
    assert output["error"] == "CRAWLER_AI_EXTRACTION_ENABLED must be true"


def test_ai_mode_requires_provider_key_before_database_or_network(monkeypatch, capsys) -> None:
    monkeypatch.setenv("CRAWLER_AI_EXTRACTION_ENABLED", "true")
    monkeypatch.delenv("CRAWLER_AI_PUBLISH_ENABLED", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("POSTGRES_DATABASE_URL", "postgresql://test:test@127.0.0.1/test")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("missing provider key must stop before network or database")

    monkeypatch.setattr("crawler.__main__.PostgreSQLEnrichmentStore", unexpected)
    monkeypatch.setattr("crawler.__main__.httpx.Client", unexpected)

    assert main(["--ai-enrich", "--source", "private-sites"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "configuration_error"
    assert output["error"] == "LLM_API_KEY is required for AI extraction"
