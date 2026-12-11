from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator

_SENSITIVE_QUERY_KEYS = {
    "accesstoken",
    "apikey",
    "auth",
    "authentication",
    "authtoken",
    "authorization",
    "clientsecret",
    "key",
    "openapivlak",
    "servicekey",
    "signature",
    "subscriptionkey",
    "token",
    "xapikey",
    "xauthtoken",
}
_SENSITIVE_QUERY_KEY_SUFFIXES = ("password", "secret", "signature", "token")


def _is_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_code: str = Field(alias="sourceCode", min_length=1)
    source_item_id: str = Field(alias="sourceItemId", min_length=1)
    source_url: AnyHttpUrl = Field(alias="sourceUrl")
    source_published_at: datetime | date | None = Field(default=None, alias="sourcePublishedAt")
    source_updated_at: datetime | date | None = Field(default=None, alias="sourceUpdatedAt")
    collected_at: datetime = Field(alias="collectedAt")
    facts: dict[str, Any]

    @field_validator("source_code", "source_item_id")
    @classmethod
    def require_nonblank_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("identifier must not be blank")
        return normalized

    @field_validator("source_url")
    @classmethod
    def reject_url_credentials(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        parsed = urlsplit(str(value))
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("source URL must not contain credentials")
        for key, _ in parse_qsl(parsed.query, keep_blank_values=True):
            normalized_key = "".join(
                character for character in key.casefold() if character.isalnum()
            )
            if normalized_key in _SENSITIVE_QUERY_KEYS or normalized_key.endswith(
                _SENSITIVE_QUERY_KEY_SUFFIXES
            ):
                raise ValueError("source URL must not contain authentication parameters")
        return value

    @field_validator("collected_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("collectedAt must include a timezone")
        return value

    @field_validator("facts")
    @classmethod
    def require_json_facts(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not value:
            raise ValueError("facts must contain at least one verified field")
        if not _is_json_value(value):
            raise ValueError("facts must contain only finite JSON values with string keys")
        return value
