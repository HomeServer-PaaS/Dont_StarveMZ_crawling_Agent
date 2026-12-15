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
    assert output["submitted_count"] == 2
    assert output["dry_run"] is True


def test_private_save_requires_database(monkeypatch, capsys) -> None:
    monkeypatch.delenv("POSTGRES_DATABASE_URL", raising=False)
    assert main(["--save-local", "--source", "private-sites"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "configuration_error"
