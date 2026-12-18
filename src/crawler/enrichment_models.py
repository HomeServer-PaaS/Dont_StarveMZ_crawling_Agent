from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ClaimField = Literal[
    "eligibility",
    "benefits",
    "period.startDate",
    "period.endDate",
    "period.displayText",
    "conditions",
    "application.method",
    "application.steps",
    "documents",
    "cautions",
]
FactText = Annotated[str, StringConstraints(min_length=1, max_length=500)]

ARRAY_FIELDS = {
    "eligibility",
    "conditions",
    "application.steps",
    "documents",
    "cautions",
}
SINGLE_FIELDS = {
    "period.startDate",
    "period.endDate",
    "period.displayText",
    "application.method",
}
BENEFIT_LABELS = {
    "금액",
    "금리",
    "지원금",
    "지원 내용",
    "할인",
    "한도",
    "혜택",
    "포인트",
}


class DetailBenefit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    label: str = Field(min_length=1, max_length=60)
    value: str = Field(min_length=1, max_length=500)


class DetailPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    start_date: date | None = Field(default=None, alias="startDate")
    end_date: date | None = Field(default=None, alias="endDate")
    display_text: str | None = Field(default=None, alias="displayText", max_length=200)


class DetailApplication(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    method: str | None = Field(default=None, max_length=300)
    steps: list[FactText] = Field(default_factory=list, max_length=20)


class ContentDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)

    schema_version: Literal[1] = Field(default=1, alias="schemaVersion")
    eligibility: list[FactText] = Field(default_factory=list, max_length=20)
    benefits: list[DetailBenefit] = Field(default_factory=list, max_length=20)
    period: DetailPeriod = Field(default_factory=DetailPeriod)
    conditions: list[FactText] = Field(default_factory=list, max_length=30)
    application: DetailApplication = Field(default_factory=DetailApplication)
    documents: list[FactText] = Field(default_factory=list, max_length=30)
    cautions: list[FactText] = Field(default_factory=list, max_length=30)


class ExtractionClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    field: ClaimField
    value: Any
    evidence: str = Field(min_length=1, max_length=1000)


class AIExtractionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    relevance: Literal["relevant", "irrelevant"]
    claims: list[ExtractionClaim] = Field(default_factory=list, max_length=100)
