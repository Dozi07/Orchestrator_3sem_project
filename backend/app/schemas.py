from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Status(StrEnum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class StepDefinition(BaseModel):
    id: str
    name: str


class ProcessOut(Record):
    id: str
    name: str
    description: str
    steps: list[StepDefinition]


class RunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    process_id: str = Field(min_length=1, max_length=32)


class Accepted(BaseModel):
    run_id: UUID
    status: Literal["pending"] = "pending"


class ImportAccepted(BaseModel):
    import_id: UUID
    status: Literal["pending"] = "pending"


class ImportTarget(BaseModel):
    id: str
    label: str
    required_files: list[str]
    max_file_bytes: int


class Timing(Record):
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    error: str | None


class RunOut(Timing):
    id: UUID
    process_id: str
    status: Status
    created_at: datetime


class StepOut(Timing):
    step: str
    name: str
    position: int
    attempt: int
    status: Status | Literal["skipped"]
    result: dict[str, Any] | None


class ImportedFileOut(Record):
    path: str
    sheet: str | None
    row_count: int


class ImportFileCheck(BaseModel):
    path: str
    filename: str | None = None
    input_path: str | None = None
    directions: list[str] = Field(default_factory=list)
    logical_sources: list[str] = Field(default_factory=list)
    mapping: str | None = None
    sheet: str | None = None
    range: str | None = None
    column_count: int | None = None
    reading: dict[str, str | None] = Field(default_factory=dict)
    source_rows: int | None
    stored_rows: int
    error: str | None = None
    coordinate: int | None = None


class SkippedFile(BaseModel):
    path: str
    reason: str


class CatalogGap(BaseModel):
    name: str
    direction: str
    reason: str


class ImportReport(BaseModel):
    files: list[ImportFileCheck]
    skipped_files: list[SkippedFile] = Field(default_factory=list)
    catalog_gaps: list[CatalogGap] = Field(default_factory=list)


class ImportDetail(Timing):
    import_id: UUID
    process_id: str
    status: Status
    created_at: datetime
    source_rows: int | None
    stored_rows: int
    report: ImportReport | None


class RunDetail(RunOut):
    steps: list[StepOut]
    imported_files: list[ImportedFileOut]
    import_report: ImportReport | None = None


class History(BaseModel):
    items: list[RunOut]
    total: int
    limit: int
    offset: int


class EventOut(Record):
    id: int
    run_id: UUID
    step: str | None
    attempt: int | None
    kind: str
    message: str
    details: dict[str, Any]
    created_at: datetime


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["available", "unavailable"]


class Error(BaseModel):
    detail: str
