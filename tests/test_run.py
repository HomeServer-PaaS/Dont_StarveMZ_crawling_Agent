from __future__ import annotations

from collections.abc import Iterable, Sequence

from crawler.backend_client import BackendSubmissionError
from crawler.models import Candidate
from crawler.run import run_sources


def make_candidate(source_code: str, item_id: str = "policy-001") -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": source_code,
            "sourceItemId": item_id,
            "sourceUrl": "https://example.invalid/policy/001",
            "collectedAt": "2026-12-11T00:00:00Z",
            "facts": {"benefitType": "TEST_ONLY"},
        }
    )


class FakeSource:
    def __init__(self, code: str, candidates: Iterable[Candidate]) -> None:
        self.code = code
        self._candidates = candidates

    def fetch(self) -> Iterable[Candidate]:
        return self._candidates


class BrokenSource:
    code = "BROKEN"

    def fetch(self) -> Iterable[Candidate]:
        raise RuntimeError("secret-bearing URL must not be logged")


class InvalidAfterFirstSource:
    code = "BROKEN"

    def fetch(self) -> Iterable[Candidate]:
        yield make_candidate(self.code, "valid-before-invalid")
        yield {}


class IterationFailureSource:
    code = "BROKEN"

    def fetch(self) -> Iterable[Candidate]:
        yield make_candidate(self.code, "valid-before-error")
        raise RuntimeError("source iteration failed")


class FakeSink:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Sequence[Candidate]]] = []

    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        self.calls.append((run_id, candidates))
        return len(candidates)


class PartiallyFailingSink:
    def submit(self, run_id: str, candidates: Sequence[Candidate]) -> int:
        raise BackendSubmissionError(status_code=503, completed_count=1)


def test_dry_run_validates_candidates_without_calling_sink() -> None:
    sink = FakeSink()
    summary = run_sources(
        [FakeSource("YOUTHCENTER", [make_candidate("YOUTHCENTER")])],
        run_id="run-1",
        dry_run=True,
        sink=sink,
    )

    assert summary.status == "succeeded"
    assert summary.sources[0].status == "dry_run"
    assert summary.candidate_count == 1
    assert summary.submitted_count == 0
    assert sink.calls == []


def test_live_run_submits_validated_candidates() -> None:
    sink = FakeSink()
    summary = run_sources(
        [FakeSource("YOUTHCENTER", [make_candidate("YOUTHCENTER")])],
        run_id="run-2",
        dry_run=False,
        sink=sink,
    )

    assert summary.status == "succeeded"
    assert summary.submitted_count == 1
    assert sink.calls[0][0] == "run-2"


def test_one_source_failure_does_not_stop_other_sources() -> None:
    sink = FakeSink()
    summary = run_sources(
        [BrokenSource(), FakeSource("GOV24", [make_candidate("GOV24")])],
        run_id="run-3",
        dry_run=False,
        sink=sink,
    )

    assert summary.status == "partial_failure"
    assert [result.status for result in summary.sources] == ["failed", "succeeded"]
    assert summary.sources[0].error_type == "RuntimeError"
    assert summary.submitted_count == 1


def test_invalid_candidate_does_not_erase_prior_valid_candidate_accounting() -> None:
    sink = FakeSink()
    summary = run_sources(
        [InvalidAfterFirstSource(), FakeSource("GOV24", [make_candidate("GOV24")])],
        run_id="run-invalid-candidate",
        dry_run=False,
        sink=sink,
    )

    assert summary.status == "partial_failure"
    assert summary.candidate_count == 2
    assert summary.submitted_count == 1
    assert summary.sources[0].status == "failed"
    assert summary.sources[0].candidate_count == 1
    assert summary.sources[0].error_type == "ValidationError"


def test_source_iteration_failure_preserves_counts_and_isolates_later_sources() -> None:
    sink = FakeSink()
    summary = run_sources(
        [IterationFailureSource(), FakeSource("GOV24", [make_candidate("GOV24")])],
        run_id="run-iteration-failure",
        dry_run=False,
        sink=sink,
    )

    assert summary.status == "partial_failure"
    assert summary.candidate_count == 2
    assert summary.submitted_count == 1
    assert summary.sources[0].candidate_count == 1
    assert summary.sources[0].error_type == "RuntimeError"


def test_source_code_mismatch_prevents_submission() -> None:
    sink = FakeSink()
    summary = run_sources(
        [FakeSource("YOUTHCENTER", [make_candidate("GOV24")])],
        run_id="run-4",
        dry_run=False,
        sink=sink,
    )

    assert summary.status == "failed"
    assert summary.sources[0].error_type == "ValueError"
    assert sink.calls == []


def test_partial_backend_failure_keeps_completed_submission_count() -> None:
    source = FakeSource(
        "YOUTHCENTER",
        [make_candidate("YOUTHCENTER", "policy-1"), make_candidate("YOUTHCENTER", "policy-2")],
    )

    summary = run_sources(
        [source],
        run_id="run-5",
        dry_run=False,
        sink=PartiallyFailingSink(),
    )

    assert summary.status == "failed"
    assert summary.candidate_count == 2
    assert summary.submitted_count == 1
    assert summary.sources[0].error_type == "BackendSubmissionError"


def test_no_sources_is_not_reported_as_success() -> None:
    summary = run_sources([], run_id="run-6", dry_run=True)

    assert summary.status == "no_sources"


def test_no_sources_does_not_require_a_backend_sink() -> None:
    summary = run_sources([], run_id="run-7", dry_run=False)

    assert summary.status == "no_sources"
