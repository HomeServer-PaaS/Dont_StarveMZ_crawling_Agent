from crawler.sources.registry import REGISTERED_SOURCES, STATIC_CATEGORIES
from crawler.sources.static_board import canonical_url


def test_banksalad_is_registered_but_not_confirmed() -> None:
    (source,) = REGISTERED_SOURCES
    assert source.code == "BANKSALAD"
    assert source.terms_confirmed is False
    assert canonical_url(source.policy.start_url, source.policy) is not None
    assert STATIC_CATEGORIES[source.code] == "청년지원"


def test_default_registry_makes_static_mode_a_no_op(monkeypatch) -> None:
    from crawler.config import Settings
    from crawler.static_run import run_static_mode

    def unexpected(*_a, **_k):
        raise AssertionError("must not run")

    monkeypatch.setattr("crawler.static_run.httpx.Client", unexpected)
    monkeypatch.setattr("crawler.static_run.DetailsContentSink", unexpected)
    settings = Settings.from_env(
        {"CRAWLER_AI_EXTRACTION_ENABLED": "true", "CRAWLER_AI_PUBLISH_ENABLED": "true"}
    )
    code, payload = run_static_mode(settings)
    assert (code, payload["status"]) == (0, "no_sources_registered")
