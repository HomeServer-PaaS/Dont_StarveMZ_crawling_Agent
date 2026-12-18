from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import SecretStr


class ConfigurationError(ValueError):
    pass


def validate_backend_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ConfigurationError("BACKEND_INGEST_URL must be a valid HTTP(S) URL") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigurationError(
            "BACKEND_INGEST_URL must be an HTTP(S) URL without credentials, query, or fragment"
        )
    return value


_CLUSTER_POSTGRES_HOST = "postgres.dont-starve-mz.svc.cluster.local"


def validate_postgres_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ConfigurationError("POSTGRES_DATABASE_URL must be a valid PostgreSQL URL") from None

    local_host = hostname in {"127.0.0.1", "::1"}
    cluster_host = hostname == _CLUSTER_POSTGRES_HOST
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not (local_host or cluster_host)
        or not parsed.username
        or not parsed.password
        or not parsed.path.strip("/")
        or parsed.query
        or parsed.fragment
        or "," in parsed.netloc
        or (port is not None and not 1 <= port <= 65535)
        or (cluster_host and port not in {None, 5432})
    ):
        raise ConfigurationError(
            "POSTGRES_DATABASE_URL must target loopback or the approved cluster PostgreSQL service"
        )
    return value


def _positive_float(environ: Mapping[str, str], name: str, default: str) -> float:
    try:
        value = float(environ.get(name, default))
    except ValueError:
        raise ConfigurationError(f"{name} must be a positive number") from None
    if not math.isfinite(value) or value <= 0:
        raise ConfigurationError(f"{name} must be a positive number")
    return value


def _positive_int(environ: Mapping[str, str], name: str, default: str) -> int:
    try:
        value = int(environ.get(name, default))
    except ValueError:
        raise ConfigurationError(f"{name} must be a positive integer") from None
    if value < 1:
        raise ConfigurationError(f"{name} must be a positive integer")
    return value


def _feature_flag(environ: Mapping[str, str], name: str) -> bool:
    value = environ.get(name, "false").strip().casefold()
    if value in {"1", "true"}:
        return True
    if value in {"", "0", "false"}:
        return False
    raise ConfigurationError(f"{name} must be true or false")


@dataclass(frozen=True)
class Settings:
    backend_ingest_url: str | None
    backend_agent_token: SecretStr | None
    postgres_database_url: SecretStr | None
    http_timeout_seconds: float
    backend_max_batch_items: int
    publish_content: bool = False
    llm_api_key: SecretStr | None = None
    crawler_ai_extraction_enabled: bool = False
    crawler_ai_publish_enabled: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        values = os.environ if environ is None else environ
        raw_token = values.get("BACKEND_AGENT_TOKEN", "").strip()
        raw_database_url = values.get("POSTGRES_DATABASE_URL", "").strip()
        raw_llm_api_key = values.get("LLM_API_KEY", "").strip()
        ai_extraction_enabled = _feature_flag(values, "CRAWLER_AI_EXTRACTION_ENABLED")
        ai_publish_enabled = _feature_flag(values, "CRAWLER_AI_PUBLISH_ENABLED")
        if ai_publish_enabled and not ai_extraction_enabled:
            raise ConfigurationError(
                "CRAWLER_AI_PUBLISH_ENABLED requires CRAWLER_AI_EXTRACTION_ENABLED"
            )
        return cls(
            backend_ingest_url=values.get("BACKEND_INGEST_URL") or None,
            backend_agent_token=SecretStr(raw_token) if raw_token else None,
            postgres_database_url=SecretStr(raw_database_url) if raw_database_url else None,
            http_timeout_seconds=_positive_float(values, "HTTP_TIMEOUT_SECONDS", "10"),
            backend_max_batch_items=_positive_int(values, "BACKEND_MAX_BATCH_ITEMS", "100"),
            publish_content=values.get("CRAWLER_PUBLISH_CONTENT", "").strip().lower()
            in {"1", "true"},
            llm_api_key=SecretStr(raw_llm_api_key) if raw_llm_api_key else None,
            crawler_ai_extraction_enabled=ai_extraction_enabled,
            crawler_ai_publish_enabled=ai_publish_enabled,
        )

    def require_backend(self) -> tuple[str, SecretStr]:
        if not self.backend_ingest_url or self.backend_agent_token is None:
            raise ConfigurationError(
                "BACKEND_INGEST_URL and BACKEND_AGENT_TOKEN are required for submission"
            )
        return validate_backend_url(self.backend_ingest_url), self.backend_agent_token

    def require_postgres(self) -> str:
        if self.postgres_database_url is None:
            raise ConfigurationError("POSTGRES_DATABASE_URL is required for PostgreSQL persistence")
        return validate_postgres_url(self.postgres_database_url.get_secret_value())

    def require_ai_api_key(self) -> str:
        if not self.crawler_ai_extraction_enabled:
            raise ConfigurationError("CRAWLER_AI_EXTRACTION_ENABLED must be true for AI extraction")
        if self.llm_api_key is None:
            raise ConfigurationError("LLM_API_KEY is required for AI extraction")
        return self.llm_api_key.get_secret_value()
