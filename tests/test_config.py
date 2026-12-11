from __future__ import annotations

import pytest

from crawler.config import ConfigurationError, Settings


def test_settings_use_bounded_defaults() -> None:
    settings = Settings.from_env({})

    assert settings.http_timeout_seconds == 10
    assert settings.backend_max_batch_items == 100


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
