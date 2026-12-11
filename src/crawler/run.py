from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from crawler.models import Candidate
from crawler.sources.base import CandidateSink, SourceAdapter


@dataclass(frozen=True)
class SourceResult:
    source_code: str
    status: Literal["dry_run", "succeeded", "failed"]
    candidate_count: int
    submitted_count: int
    error_type: str | None = None


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    status: Literal["no_sources", "succeeded", "partial_failure", "failed"]
    dry_run: bool
    source_count: int
    candidate_count: int
    submitted_count: int
    sources: tuple[SourceResult, ...]


def run_sources(
    sources: Iterable[SourceAdapter],
    *,
    run_id: str,
    dry_run: bool,
    sink: CandidateSink | None = None,
) -> RunSummary:
    if not run_id.strip():
        raise ValueError("run_id must not be blank")

    source_list = tuple(sources)
    if not source_list:
        return RunSummary(run_id, "no_sources", dry_run, 0, 0, 0, ())
    if not dry_run and sink is None:
        raise ValueError("A sink is required when dry_run is false")

    results: list[SourceResult] = []
    for source in source_list:
        source_code = type(source).__name__
        candidate_count = 0
        try:
            raw_code = source.code
            if not isinstance(raw_code, str) or not raw_code.strip():
                raise ValueError("Source code must not be blank")
            source_code = raw_code.strip()

            candidates: list[Candidate] = []
            for raw_candidate in source.fetch():
                candidates.append(Candidate.model_validate(raw_candidate))
                candidate_count += 1
            if any(candidate.source_code != source_code for candidate in candidates):
                raise ValueError("Candidate source code does not match its adapter")

            submitted_count = 0
            if dry_run:
                status: Literal["dry_run", "succeeded", "failed"] = "dry_run"
            elif candidates:
                if sink is None:
                    raise ValueError("A sink is required when dry_run is false")
                submitted_count = sink.submit(run_id, candidates)
                if not 0 <= submitted_count <= candidate_count:
                    raise ValueError("Sink returned an invalid submitted candidate count")
                status = "succeeded"
            else:
                status = "succeeded"

            results.append(SourceResult(source_code, status, candidate_count, submitted_count))
        except Exception as exc:
            completed_count = getattr(exc, "completed_count", 0)
            if type(completed_count) is not int or not 0 <= completed_count <= candidate_count:
                completed_count = 0
            results.append(
                SourceResult(
                    source_code,
                    "failed",
                    candidate_count,
                    completed_count,
                    type(exc).__name__,
                )
            )

    failure_count = sum(result.status == "failed" for result in results)
    if failure_count == 0:
        status = "succeeded"
    elif failure_count == len(results):
        status = "failed"
    else:
        status = "partial_failure"

    return RunSummary(
        run_id=run_id,
        status=status,
        dry_run=dry_run,
        source_count=len(results),
        candidate_count=sum(result.candidate_count for result in results),
        submitted_count=sum(result.submitted_count for result in results),
        sources=tuple(results),
    )
