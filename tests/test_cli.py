from __future__ import annotations

import json
from pathlib import Path

from crawler.__main__ import main


def test_fixture_dry_run_prints_counts_without_backend_configuration(capsys) -> None:
    fixture = Path(__file__).parent / "fixtures" / "dry-run-candidates.json"

    exit_code = main(["--dry-run", "--fixture", str(fixture)])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["status"] == "succeeded"
    assert output["candidate_count"] == 1
    assert output["submitted_count"] == 0


def test_cli_without_verified_sources_fails_closed(capsys) -> None:
    exit_code = main(["--dry-run"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert output["status"] == "no_sources"
