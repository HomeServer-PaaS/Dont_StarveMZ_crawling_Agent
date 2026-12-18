import pytest

from crawler.sources.static_http import (
    ChangeMarker,
    SourceStatusError,
    assess_response,
    conditional_headers,
)


def test_conditional_headers_and_304_keep_change_markers() -> None:
    marker = ChangeMarker('W/"rev1"', "Wed, 21 Oct 2015 07:28:00 GMT")
    assert conditional_headers(marker) == {
        "If-None-Match": 'W/"rev1"',
        "If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT",
    }
    decision = assess_response(
        304, {"ETag": '"rev2"'}, None, marker, sent_headers=conditional_headers(marker)
    )
    assert decision.status == "UNCHANGED"
    assert decision.body is None
    assert decision.marker == ChangeMarker('"rev2"', marker.last_modified)
    mixed = ChangeMarker('"bad"\r\nX-Injected: 1', marker.last_modified)
    fallback = assess_response(304, {}, None, mixed, sent_headers=conditional_headers(mixed))
    assert fallback.marker == ChangeMarker(None, marker.last_modified)


def test_200_replaces_stale_markers_and_returns_body() -> None:
    previous = ChangeMarker('"old"', "Wed, 21 Oct 2015 07:28:00 GMT")
    result = assess_response(
        200,
        {"etag": '"new"', "content-type": "text/html; charset=utf-8"},
        "<main>새 글</main>",
        previous,
    )
    assert result.status == "BODY"
    assert result.body == "<main>새 글</main>"
    assert result.marker == ChangeMarker('"new"', None)
    assert assess_response(200, {"content-type": "text/html"}, "", previous).marker == (
        ChangeMarker()
    )


def test_invalid_or_injected_markers_never_make_request_headers() -> None:
    assert conditional_headers(ChangeMarker('"ok"\r\nX-Token: bad', "not a date")) == {}
    assert conditional_headers(ChangeMarker("unquoted", "Wed, 21 Oct 2015 07:28:00 GMT")) == {
        "If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT"
    }
    assert (
        assess_response(
            200, {"content-type": "text/html", "ETag": "bad", "LAST-MODIFIED": "bad"}, "body"
        ).marker
        == ChangeMarker()
    )


@pytest.mark.parametrize("status", [403, 429, 500, 302])
def test_blocked_and_unsupported_statuses_fail(status: int) -> None:
    with pytest.raises(SourceStatusError) as caught:
        assess_response(status, {}, None)
    assert caught.value.status == status


def test_304_without_request_marker_or_with_body_fails() -> None:
    with pytest.raises(ValueError):
        assess_response(304, {}, None)
    marker = ChangeMarker('"rev"')
    with pytest.raises(ValueError):
        assess_response(304, {}, None, marker)
    with pytest.raises(ValueError):
        assess_response(304, {}, None, marker, sent_headers={"If-None-Match": '"other"'})
    with pytest.raises(ValueError):
        assess_response(304, {}, "unexpected", marker, sent_headers=conditional_headers(marker))
    with pytest.raises(ValueError):
        assess_response(200, {"content-type": "text/html"}, None)
    with pytest.raises(ValueError):
        assess_response(200, {"content-type": "text/html"}, "x" * 200_001)
    with pytest.raises(ValueError):
        assess_response(200, {"content-type": "application/json"}, "{}")
