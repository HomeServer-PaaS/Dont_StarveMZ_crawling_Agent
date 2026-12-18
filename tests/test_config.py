from __future__ import annotations

import pytest

from crawler.config import ConfigurationError, Settings, validate_postgres_url


def test_settings_use_bounded_defaults() -> None:
    settings = Settings.from_env({})

    assert settings.http_timeout_seconds == 10
    assert settings.backend_max_batch_items == 100
    assert settings.postgres_database_url is None


def test_postgres_url_accepts_loopback_and_approved_cluster_service() -> None:
    urls = [
        "postgresql://portal_app:local-password@127.0.0.1:5432/guljima_mz_portal",
        "postgres://portal_app:local-password@[::1]/test_db",
        "postgresql://crawler_writer:secret@postgres.dont-starve-mz.svc.cluster.local:5432/guljima_mz_portal",
    ]

    for url in urls:
        assert validate_postgres_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://portal_app:password@db.example/guljima_mz_portal",
        "postgresql://portal_app:password@postgres.default.svc.cluster.local/guljima_mz_portal",
        "postgresql://portal_app:password@postgres.dont-starve-mz.svc.cluster.local:5433/guljima_mz_portal",
        "postgresql://portal_app:password@127.0.0.1/guljima_mz_portal?host=db.example",
        "postgresql://portal_app:password@127.0.0.1/guljima_mz_portal#fragment",
        "postgresql://portal_app:password@127.0.0.1,::1/guljima_mz_portal",
        "postgresql://portal_app@127.0.0.1/guljima_mz_portal",
        "https://portal_app:password@127.0.0.1/guljima_mz_portal",
        "postgresql://portal_app:password@127.0.0.1:99999/guljima_mz_portal",
    ],
)
def test_postgres_url_rejects_unapproved_hosts_and_overrides(url: str) -> None:
    with pytest.raises(ConfigurationError):
        validate_postgres_url(url)


def test_postgres_database_url_is_secret_in_settings_repr() -> None:
    settings = Settings.from_env(
        {
            "POSTGRES_DATABASE_URL": (
                "postgresql://portal_app:private-db-password@127.0.0.1:5432/guljima_mz_portal"
            )
        }
    )

    assert "private-db-password" not in repr(settings)


def test_postgres_database_url_is_required_only_for_local_persistence() -> None:
    settings = Settings.from_env({})

    with pytest.raises(ConfigurationError, match="POSTGRES_DATABASE_URL"):
        settings.require_postgres()


def test_backend_credentials_are_required_only_when_submission_is_requested() -> None:
    settings = Settings.from_env({})

    with pytest.raises(ConfigurationError, match="required for submission"):
        settings.require_backend()


def test_settings_do_not_expose_the_token_in_repr() -> None:
    settings = Settings.from_env(
        {
            "BACKEND_INGEST_URL": "https://backend.example/ingest",
            "BACKEND_AGENT_TOKEN": "private-test-token",
        }
    )

    assert "private-test-token" not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:password@backend.example/ingest",
        "https://backend.example/ingest?token=secret",
        "https://backend.example/ingest#fragment",
        "file:///tmp/ingest",
        "https://[invalid/ingest",
    ],
)
def test_backend_url_rejects_credentials_query_and_invalid_schemes(url: str) -> None:
    settings = Settings.from_env(
        {
            "BACKEND_INGEST_URL": url,
            "BACKEND_AGENT_TOKEN": "private-test-token",
        }
    )

    with pytest.raises(ConfigurationError):
        settings.require_backend()


def test_settings_reject_nonpositive_timeouts_and_batch_sizes() -> None:
    with pytest.raises(ConfigurationError, match="HTTP_TIMEOUT_SECONDS"):
        Settings.from_env({"HTTP_TIMEOUT_SECONDS": "0"})
    with pytest.raises(ConfigurationError, match="BACKEND_MAX_BATCH_ITEMS"):
        Settings.from_env({"BACKEND_MAX_BATCH_ITEMS": "-1"})


def test_publish_content_is_off_unless_explicitly_enabled() -> None:
    assert Settings.from_env({}).publish_content is False
    assert Settings.from_env({"CRAWLER_PUBLISH_CONTENT": "true"}).publish_content is True
    assert Settings.from_env({"CRAWLER_PUBLISH_CONTENT": "no"}).publish_content is False


def test_ai_extraction_and_publishing_are_off_by_default() -> None:
    settings = Settings.from_env({})

    assert settings.crawler_ai_extraction_enabled is False
    assert settings.crawler_ai_publish_enabled is False


def test_ai_publishing_requires_extraction() -> None:
    with pytest.raises(ConfigurationError, match="requires CRAWLER_AI_EXTRACTION_ENABLED"):
        Settings.from_env({"CRAWLER_AI_PUBLISH_ENABLED": "true"})


def test_ai_api_key_is_required_only_when_extraction_is_enabled() -> None:
    settings = Settings.from_env({})
    assert settings.llm_api_key is None

    enabled = Settings.from_env(
        {"CRAWLER_AI_EXTRACTION_ENABLED": "true", "LLM_API_KEY": "fixture-key"}
    )
    assert enabled.require_ai_api_key() == "fixture-key"

    missing = Settings.from_env({"CRAWLER_AI_EXTRACTION_ENABLED": "true"})
    with pytest.raises(ConfigurationError, match="LLM_API_KEY"):
        missing.require_ai_api_key()


def test_ai_api_key_is_redacted_from_settings_repr() -> None:
    settings = Settings.from_env(
        {"CRAWLER_AI_EXTRACTION_ENABLED": "true", "LLM_API_KEY": "private-fixture-key"}
    )

    assert "private-fixture-key" not in repr(settings)
