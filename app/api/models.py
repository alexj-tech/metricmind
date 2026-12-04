"""Request and response models.

v1 models are FROZEN: they are part of the public contract. Adding an optional
field is allowed, but removing or renaming a field, or making a new field
required, is a breaking change. tests/test_contract.py enforces this against
the snapshot in contracts/openapi_v1.json.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt


def _iso_text_only(value):
    # Accept "2026-01-01" but not numbers: by default 0 would quietly become 1970-01-01
    if value is not None and not isinstance(value, (str, date)):
        raise ValueError("dates must be ISO strings like 2026-01-31")
    return value


IsoDate = Annotated[date, BeforeValidator(_iso_text_only)]

# ---------------------------------------------------------------------- v1


class MetricSummaryV1(BaseModel):
    name: str
    label: str
    description: str
    unit: str


class MetricDetailV1(MetricSummaryV1):
    dimensions: list[str]


class QueryRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: str = Field(examples=["avg_temperature"])
    dimensions: list[str] = Field(default=[], max_length=3, examples=[["city"]])
    filters: dict[str, list[str]] = Field(default={}, examples=[{"province": ["Munster"]}])
    start_date: IsoDate | None = None
    end_date: IsoDate | None = None


class QueryResponseV1(BaseModel):
    metric: str
    unit: str
    columns: list[str]
    rows: list[dict[str, str | float | int | None]]


# ---------------------------------------------------------------------- v2


class DimensionV2(BaseModel):
    name: str
    label: str
    description: str
    type: str


class MetricV2(BaseModel):
    name: str
    label: str
    description: str
    unit: str
    synonyms: list[str]
    dimensions: list[DimensionV2]


class MetricPageV2(BaseModel):
    items: list[MetricV2]
    total: int
    limit: int
    offset: int


class QueryRequestV2(QueryRequestV1):
    order_by: str | None = Field(default=None, description="'value' or one of the requested dimensions")
    order: Literal["asc", "desc"] = "asc"
    limit: StrictInt = Field(default=100, ge=1, le=1000)


class QueryMetaV2(BaseModel):
    metric: str
    unit: str
    row_count: int
    duration_ms: float
    api_version: str = "2"
    sql: str | None = Field(default=None, description="Generated SQL. Only returned to users with the Admin scope.")


class QueryResponseV2(BaseModel):
    data: list[dict[str, str | float | int | None]]
    meta: QueryMetaV2


class SearchHitV2(BaseModel):
    name: str
    label: str
    description: str
    score: float


class SearchResponseV2(BaseModel):
    query: str
    results: list[SearchHitV2]


class AskRequestV2(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    question: str = Field(
        min_length=3, max_length=300, examples=["Which Irish city had the highest average temperature yesterday?"]
    )


class InterpretationV2(BaseModel):
    metric: str
    dimensions: list[str]
    filters: dict[str, list[str]]
    start_date: date | None
    end_date: date | None
    order_by: str | None
    order: Literal["asc", "desc"]
    limit: int
    period: str
    match_score: float
    notes: list[str]


class AskResponseV2(BaseModel):
    question: str
    answer: str
    interpretation: InterpretationV2
    data: list[dict[str, str | float | int | None]]
    meta: QueryMetaV2
