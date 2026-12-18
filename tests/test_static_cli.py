from unittest.mock import MagicMock, patch

import pytest

from crawler.__main__ import main
from crawler.config import Settings
from crawler.models import Candidate
from crawler.sources.static_board import SourcePolicy
from crawler.sources.static_runner import RegisteredSource
from crawler.sources.static_sink import DetailsContentSink
from crawler.static_run import run_static_mode

_URL = "postgresql://test:unit-secret@127.0.0.1/test"


def _settings(**env) -> Settings:
    return Settings.from_env(env)


def _unexpected(*_a, **_k):
    raise AssertionError("must not run")


def _candidate(details=None) -> Candidate:
    return Candidate.model_validate(
        {
            "sourceCode": "TEST",
            "sourceItemId": "1",
            "sourceUrl": "https://benefits.example.org/article/1",
            "collectedAt": "2026-12-15T00:00:00Z",
            "facts": {
                "posting": {"title": "t", "category": "청년지원", "summary": "s", "body": "b"},
                "details": details if details is not None else {"schemaVersion": 1},
            },
        }
    )


def test_flags_off_fails_closed(monkeypatch, capsys) -> None:
    for name in ("CRAWLER_AI_EXTRACTION_ENABLED", "CRAWLER_AI_PUBLISH_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("crawler.static_run.httpx.Client", _unexpected)
    assert main(["--static-sources"]) == 2
    assert "configuration_error" in capsys.readouterr().out


def test_empty_registry_makes_no_request_or_db_access(monkeypatch) -> None:
    monkeypatch.setattr("crawler.static_run.httpx.Client", _unexpected)
    monkeypatch.setattr("crawler.static_run.DetailsContentSink", _unexpected)
    settings = _settings(CRAWLER_AI_EXTRACTION_ENABLED="true", CRAWLER_AI_PUBLISH_ENABLED="true")
    code, payload = run_static_mode(settings)
    assert (code, payload["status"]) == (0, "no_sources_registered")


def test_unconfirmed_sources_are_treated_as_empty(monkeypatch) -> None:
    monkeypatch.setattr("crawler.static_run.httpx.Client", _unexpected)
    policy = SourcePolicy(
        start_url="https://benefits.example.org/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board",),
    )
    settings = _settings(CRAWLER_AI_EXTRACTION_ENABLED="true", CRAWLER_AI_PUBLISH_ENABLED="true")
    code, payload = run_static_mode(settings, [RegisteredSource("T", policy)], {})
    assert payload["status"] == "no_sources_registered"


def test_option_is_exclusive_with_source() -> None:
    with pytest.raises(SystemExit):
        main(["--static-sources", "--source", "private-sites"])


def test_sink_inserts_new_rows_only_with_details() -> None:
    cursor = MagicMock()
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    with patch("crawler.sources.static_sink.psycopg.connect") as connect:
        connect.return_value.__enter__.return_value = connection
        assert DetailsContentSink(_URL).submit("r1", [_candidate()]) == 1
    sql, row = cursor.execute.call_args.args
    assert "ON CONFLICT (source_code, source_item_id) DO NOTHING" in sql
    assert "details" in sql and "UPDATE" not in sql
    assert row[0:2] == ("TEST", "1")


def test_sink_rejects_missing_details_and_large_batches() -> None:
    sink = DetailsContentSink(_URL)
    with pytest.raises(ValueError):
        sink.submit("r1", [_candidate({"schemaVersion": 2})])
    with pytest.raises(ValueError):
        sink.submit("r1", [_candidate()] * 4)


def test_registered_source_runs_end_to_end_with_new_posts_only(monkeypatch) -> None:
    import json

    import httpx

    body = "대상은 만 19세 청년입니다. 월 최대 20만원을 지원합니다."
    pages = {
        "/board": '<a href="/article/1">월세 지원</a><a href="/article/2">기존 글</a>',
        "/article/1": f"<p>{body}</p>",
    }
    seen_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gms.ssafy.io":
            prompt = json.loads(request.content)["input"]
            if "article_indices" in prompt:
                answer = {"article_indices": [0, 1], "next_page_indices": []}
            else:
                answer = {
                    "relevance": "relevant",
                    "claims": [
                        {
                            "field": "benefits",
                            "value": {"label": "지원금", "value": "월 최대 20만원"},
                            "evidence": "월 최대 20만원을 지원합니다.",
                        }
                    ],
                }
            return httpx.Response(200, json={"output_text": json.dumps(answer)})
        seen_paths.append(request.url.path)
        return httpx.Response(
            200, text=pages[request.url.path], headers={"content-type": "text/html"}
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        "crawler.static_run.httpx.Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    from crawler.sources.static_board import article_id

    policy = SourcePolicy(
        start_url="https://benefits.example.org/board",
        allowed_hosts=("benefits.example.org",),
        allowed_path_prefixes=("/board", "/article/"),
    )
    existing = {("TEST", article_id("https://benefits.example.org/article/2", policy))}
    saved: list[Candidate] = []

    class FakeSink:
        def __init__(self, _url):
            pass

        def existing_keys(self, _codes):
            return existing

        def submit(self, _run_id, candidates):
            saved.extend(candidates)
            return len(candidates)

    monkeypatch.setattr("crawler.static_run.DetailsContentSink", FakeSink)
    settings = _settings(
        CRAWLER_AI_EXTRACTION_ENABLED="true",
        CRAWLER_AI_PUBLISH_ENABLED="true",
        LLM_API_KEY="k",
        POSTGRES_DATABASE_URL=_URL,
    )
    code, payload = run_static_mode(
        settings, [RegisteredSource("TEST", policy, terms_confirmed=True)], {"TEST": "청년지원"}
    )
    assert code == 0 and payload["status"] == "succeeded"
    assert [c.source_url.path for c in saved] == ["/article/1"]
    assert "/article/2" not in seen_paths
    assert saved[0].facts["details"]["benefits"][0]["value"] == "월 최대 20만원"
