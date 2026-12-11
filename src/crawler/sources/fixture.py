from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from crawler.models import Candidate


class FixtureError(ValueError):
    pass


class JsonFixtureSource:
    code = "DRY_RUN_FIXTURE"

    def __init__(self, path: Path) -> None:
        self._path = path

    def fetch(self) -> list[Candidate]:
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except OSError:
            raise FixtureError("Fixture file could not be read") from None
        except json.JSONDecodeError:
            raise FixtureError("Fixture file is not valid JSON") from None

        if not isinstance(payload, list):
            raise FixtureError("Fixture file must contain a JSON array")

        candidates: list[Candidate] = []
        for item in payload:
            try:
                candidate = Candidate.model_validate(item)
            except ValidationError:
                raise FixtureError("Fixture contains an invalid candidate") from None
            if candidate.source_code != self.code:
                raise FixtureError("Fixture candidates must use the DRY_RUN_FIXTURE source code")
            candidates.append(candidate)
        return candidates
