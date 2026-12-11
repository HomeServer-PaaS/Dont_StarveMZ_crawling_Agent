from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol

from crawler.models import Candidate


class SourceAdapter(Protocol):
    @property
    def code(self) -> str: ...

    def fetch(self) -> Iterable[Candidate]: ...


class CandidateSink(Protocol):
    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int: ...
