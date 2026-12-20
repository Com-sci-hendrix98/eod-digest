from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Status(StrEnum):
    on_track = "on_track"
    blocked = "blocked"
    absent = "absent"


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    contractor: Annotated[str, Field(min_length=1, max_length=200)]
    client: Annotated[str, Field(min_length=1, max_length=200)]
    hours: Annotated[float, Field(ge=0, le=24)] | None
    tasks: Annotated[list[str], Field(max_length=100)]
    status: Status
    blockers: Annotated[list[str], Field(max_length=100)]
    timestamp: str | None = Field(description="Time sent in DD/MM/YYYY HH:MM:SS format, or null if unavailable")

    @field_validator("contractor", "client")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Must not be blank")
        return value.strip()

    @field_validator("timestamp")
    @classmethod
    def valid_timestamp(cls, value: str | None) -> str | None:
        if value is not None:
            parsed = datetime.strptime(value, "%d/%m/%Y %H:%M:%S")
            if parsed.strftime("%d/%m/%Y %H:%M:%S") != value:
                raise ValueError("Expected DD/MM/YYYY HH:MM:SS")
        return value


class PasteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, Field(min_length=1, max_length=100_000)]


class Row(BaseModel):
    id: int
    original: str
    extraction: Extraction | None
    submitted_at: str | None
    received_at: datetime | None
    processed_at: datetime | None
    display_client: str | None
    ai_extraction: Extraction | None
    failure_details: dict[str, Any] | None
    manual_corrections: list[ManualCorrection]
    extraction_source: Literal["ai", "manual", "needs_review"]
    needs_review: bool


class ManualCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer: Annotated[str, Field(min_length=1, max_length=120)]
    extraction: Extraction

    @field_validator("extraction", mode="before")
    @classmethod
    def validate_extraction_json(cls, value):
        if isinstance(value, dict):
            return Extraction.model_validate_json(json.dumps(value))
        return value

    @field_validator("reviewer")
    @classmethod
    def nonblank_reviewer(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Reviewer name must not be blank")
        return value.strip()


class ManualCorrection(BaseModel):
    id: int
    update_id: int
    extraction: Extraction
    corrected_at: datetime
    reviewer: str
    attribution: Literal["unauthenticated_local"] = "unauthenticated_local"
    authenticated: Literal[False] = False


class BatchUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    input_tokens: Annotated[int, Field(ge=0)] | None
    output_tokens: Annotated[int, Field(ge=0)] | None
    total_tokens: Annotated[int, Field(ge=0)] | None
    cached_input_tokens: Annotated[int, Field(ge=0)] | None
    reasoning_tokens: Annotated[int, Field(ge=0)] | None = None
    models: list[str]
    provider: str = "unknown"
    billing_tier: Literal["free", "paid", "unknown"] = "unknown"
    attempt_count: Annotated[int, Field(ge=0)]
    usage_status: Literal["complete", "partial", "unavailable"]
    estimated_cost_usd: Annotated[float, Field(ge=0)] | None
    cost_status: Literal["estimated", "free_tier", "unavailable"] = "unavailable"
    pricing_model: str | None
    pricing_source: str | None
    pricing_effective_date: str | None
    input_price_per_million: str | None
    output_price_per_million: str | None
    cached_input_price_per_million: str | None


class ClientSummary(BaseModel):
    client: str
    paragraph: str
    usable_update_count: int
    needs_review_count: int


class BatchClientSummaries(BaseModel):
    batch_id: str
    clients: list[ClientSummary]


class RepeatedBlockerOccurrence(BaseModel):
    update_id: int
    batch_id: str
    contractor: str
    client: str
    blocker: str


class RepeatedBlocker(BaseModel):
    blocker: str
    occurrence_count: int
    occurrences: list[RepeatedBlockerOccurrence]


class RowRepeatedBlockers(BaseModel):
    update_id: int
    blockers: list[RepeatedBlocker]


class BatchRepeatedBlockers(BaseModel):
    batch_id: str
    rows: list[RowRepeatedBlockers]


class Batch(BaseModel):
    id: str
    created_at: str
    rows: list[Row]
    usage: BatchUsage


class BatchInfo(BaseModel):
    id: str
    created_at: str
    count: int
    usage: BatchUsage
