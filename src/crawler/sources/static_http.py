from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from email.utils import format_datetime, parsedate_to_datetime

_MAX_BODY_CHARS = 200_000
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]*"\Z')


@dataclass(frozen=True)
class ChangeMarker:
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True)
class OfflineResponse:
    status: str
    marker: ChangeMarker
    body: str | None


class SourceStatusError(RuntimeError):
    def __init__(self, status: int) -> None:
        super().__init__(f"Source returned HTTP {status}")
        self.status = status


def _valid_etag(value: str | None) -> str | None:
    return value if isinstance(value, str) and _ETAG.fullmatch(value) else None


def _valid_http_date(value: str | None) -> str | None:
    if not isinstance(value, str) or len(value) > 100 or "\r" in value or "\n" in value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            return None
        return format_datetime(parsed.astimezone(UTC), usegmt=True)
    except TypeError, ValueError, OverflowError:
        return None


def conditional_headers(marker: ChangeMarker) -> dict[str, str]:
    headers: dict[str, str] = {}
    if etag := _valid_etag(marker.etag):
        headers["If-None-Match"] = etag
    if last_modified := _valid_http_date(marker.last_modified):
        headers["If-Modified-Since"] = last_modified
    return headers


def assess_response(
    status_code: int,
    headers: Mapping[str, str],
    body: str | None,
    previous: ChangeMarker = ChangeMarker(),
    *,
    sent_headers: Mapping[str, str] | None = None,
) -> OfflineResponse:
    if status_code in {403, 429}:
        raise SourceStatusError(status_code)
    if status_code not in {200, 304}:
        raise SourceStatusError(status_code)

    received = {key.lower(): value for key, value in headers.items()}
    etag = _valid_etag(received.get("etag"))
    modified = _valid_http_date(received.get("last-modified"))
    if status_code == 304:
        expected = conditional_headers(previous)
        sent = {key.lower(): value for key, value in (sent_headers or {}).items()}
        if (
            not expected
            or not any(sent.get(key.lower()) == value for key, value in expected.items())
            or body
        ):
            raise ValueError("304 requires a matching conditional request and no response body")
        return OfflineResponse(
            "UNCHANGED",
            ChangeMarker(
                etag or _valid_etag(previous.etag),
                modified or _valid_http_date(previous.last_modified),
            ),
            None,
        )
    if (
        body is None
        or len(body) > _MAX_BODY_CHARS
        or "text/html" not in received.get("content-type", "").lower()
    ):
        raise ValueError("200 requires bounded HTML response body")
    return OfflineResponse("BODY", ChangeMarker(etag, modified), body)
