"""Request and response schemas for data exports, and the worker's internal snapshot."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from app.applications.streams import StreamPatternError, validate_stream_pattern

ExportSchedule = Literal["hourly", "daily"]
# File format: Parquet (typed, compressed) or gzipped CSV with a header row.
ExportFormat = Literal["parquet", "csv"]
ExportState = Literal["draft", "active", "paused", "failing"]
# Stripped before the length check, so "   " is refused rather than stored empty.
Name = Annotated[
    str,
    BeforeValidator(lambda v: v.strip() if isinstance(v, str) else v),
    Field(min_length=1, max_length=120),
]

# S3 bucket naming rules (the strict ones: no upper case, no underscores).
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
REGION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# A key prefix: path segments of safe characters, no leading or trailing slash, no "..".
PREFIX_SEGMENT_RE = re.compile(r"^[A-Za-z0-9!_.*'()=-]{1,128}$")
MAX_APPLICATIONS = 256
MAX_STREAMS = 64


def _endpoint(value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("endpoint_url must be an http or https URL, for example https://s3.eu-central-1.amazonaws.com")
    if parts.username or parts.password:
        raise ValueError("endpoint_url must not contain a user or password; use the access keys")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError("endpoint_url must be the service URL only; put the bucket and prefix in their own fields")
    return value


def _bucket(value: str) -> str:
    value = value.strip()
    if not BUCKET_RE.match(value) or ".." in value:
        raise ValueError("bucket must be 3-63 characters: lower-case letters, digits, '.' and '-'")
    return value


def _region(value: str) -> str:
    value = value.strip()
    if not REGION_RE.match(value):
        raise ValueError("region must use lower-case letters, digits and '-', for example eu-central-1")
    return value


def _prefix(value: str) -> str:
    value = value.strip().strip("/")
    if not value:
        return ""
    if len(value) > 512:
        raise ValueError("prefix must be at most 512 characters")
    for segment in value.split("/"):
        if segment in {".", ".."} or not PREFIX_SEGMENT_RE.match(segment):
            raise ValueError("prefix segments use letters, digits and !_.*'()=- and are separated by '/'")
    return value


def _streams(values: list[str]) -> list[str]:
    if len(values) > MAX_STREAMS:
        raise ValueError(f"at most {MAX_STREAMS} stream patterns")
    out: list[str] = []
    for value in values:
        try:
            cleaned = validate_stream_pattern(value)
        except StreamPatternError as exc:
            raise ValueError(str(exc)) from exc
        if cleaned not in out:
            out.append(cleaned)
    return out


def _application_ids(values: list[uuid.UUID]) -> list[uuid.UUID]:
    if len(values) > MAX_APPLICATIONS:
        raise ValueError(f"at most {MAX_APPLICATIONS} applications")
    return list(dict.fromkeys(values))


# ---- destinations -------------------------------------------------------------


class DestinationConnection(BaseModel):
    """Everything needed to reach a bucket: used to create a destination or to test one before saving."""

    endpoint_url: str = Field(min_length=1, max_length=2048)
    region: str = Field(default="us-east-1", max_length=64)
    bucket: str = Field(min_length=3, max_length=63)
    prefix: str = Field(default="", max_length=512)
    path_style: bool = False
    access_key_id: str = Field(min_length=1, max_length=256)
    secret_access_key: str = Field(min_length=1, max_length=512)

    @field_validator("endpoint_url")
    @classmethod
    def _e(cls, value: str) -> str:
        return _endpoint(value)

    @field_validator("region")
    @classmethod
    def _r(cls, value: str) -> str:
        return _region(value)

    @field_validator("bucket")
    @classmethod
    def _b(cls, value: str) -> str:
        return _bucket(value)

    @field_validator("prefix")
    @classmethod
    def _p(cls, value: str) -> str:
        return _prefix(value)

    @field_validator("access_key_id")
    @classmethod
    def _key_id(cls, value: str) -> str:
        return value.strip()


class DestinationCreate(DestinationConnection):
    name: Name


class DestinationUpdate(BaseModel):
    """Omitted fields keep their value; the secret key is kept unless a new one is given."""

    name: Name | None = None
    endpoint_url: str | None = Field(default=None, min_length=1, max_length=2048)
    region: str | None = Field(default=None, max_length=64)
    bucket: str | None = Field(default=None, min_length=3, max_length=63)
    prefix: str | None = Field(default=None, max_length=512)
    path_style: bool | None = None
    access_key_id: str | None = Field(default=None, min_length=1, max_length=256)
    secret_access_key: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("endpoint_url")
    @classmethod
    def _e(cls, value: str | None) -> str | None:
        return None if value is None else _endpoint(value)

    @field_validator("region")
    @classmethod
    def _r(cls, value: str | None) -> str | None:
        return None if value is None else _region(value)

    @field_validator("bucket")
    @classmethod
    def _b(cls, value: str | None) -> str | None:
        return None if value is None else _bucket(value)

    @field_validator("prefix")
    @classmethod
    def _p(cls, value: str | None) -> str | None:
        return None if value is None else _prefix(value)


class DestinationResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    kind: str
    endpoint_url: str
    region: str
    bucket: str
    prefix: str
    path_style: bool
    access_key_id: str
    last_tested_at: datetime | None
    last_test_ok: bool | None
    last_test_error: str | None
    created_at: datetime
    updated_at: datetime


class ConnectionTestResult(BaseModel):
    ok: bool
    error: str | None = None


# ---- exports ------------------------------------------------------------------


ColumnType = Literal["string", "int64", "float64", "bool", "timestamp"]
# A field of the payload: keys separated by dots, no quotes or brackets.
_FIELD_PATH = re.compile(r"^[A-Za-z0-9_\-]{1,64}(\.[A-Za-z0-9_\-]{1,64}){0,7}$")
_COLUMN_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
MAX_COLUMNS = 50


class ExportColumn(BaseModel):
    """A payload field written as its own typed Parquet column ``data_<name>``.

    ``hash`` writes a salted SHA-256 (hex) instead of the value: rows stay joinable, the value does not
    leave. Set ``include_data`` false on the export so the raw payload, which still holds it, stays home.
    """

    name: str
    path: str
    type: ColumnType = "string"
    hash: bool = False

    @field_validator("name")
    @classmethod
    def _n(cls, value: str) -> str:
        if not _COLUMN_NAME.fullmatch(value):
            raise ValueError("column name: lower-case letters, digits and '_', starting with a letter (max 63)")
        return value

    @field_validator("path")
    @classmethod
    def _p(cls, value: str) -> str:
        if not _FIELD_PATH.fullmatch(value):
            raise ValueError("field path: keys of letters, digits, '_' or '-', separated by '.' (max 8 levels)")
        return value


def _columns(values: list[ExportColumn]) -> list[ExportColumn]:
    if len(values) > MAX_COLUMNS:
        raise ValueError(f"at most {MAX_COLUMNS} columns")
    names = [c.name for c in values]
    if len(set(names)) != len(names):
        raise ValueError("column names must be unique")
    return values


class ExportCreate(BaseModel):
    name: Name
    destination_id: uuid.UUID
    application_ids: list[uuid.UUID] = Field(default_factory=list)
    streams: list[str] = Field(default_factory=list)
    schedule: ExportSchedule = "hourly"
    format: ExportFormat = "parquet"
    # Payload fields as typed columns, and whether the whole payload (``data``, JSON) is written too.
    columns: list[ExportColumn] = Field(default_factory=list)
    include_data: bool = True
    # First data to export, by the time MeteorCloud received it. Omitted = from now on.
    # An earlier time backfills what is still stored (DATAPLANE_RETENTION_APP_DAYS).
    start_at: datetime | None = None
    # Create and switch on in one step (the destination must have passed its test).
    activate: bool = False

    @field_validator("application_ids")
    @classmethod
    def _a(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return _application_ids(value)

    @field_validator("streams")
    @classmethod
    def _s(cls, value: list[str]) -> list[str]:
        return _streams(value)

    @field_validator("columns")
    @classmethod
    def _c(cls, value: list[ExportColumn]) -> list[ExportColumn]:
        return _columns(value)


class ExportUpdate(BaseModel):
    name: Name | None = None
    destination_id: uuid.UUID | None = None
    application_ids: list[uuid.UUID] | None = None
    streams: list[str] | None = None
    schedule: ExportSchedule | None = None
    format: ExportFormat | None = None
    columns: list[ExportColumn] | None = None
    include_data: bool | None = None

    @field_validator("application_ids")
    @classmethod
    def _a(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return None if value is None else _application_ids(value)

    @field_validator("streams")
    @classmethod
    def _s(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _streams(value)

    @field_validator("columns")
    @classmethod
    def _c(cls, value: list[ExportColumn] | None) -> list[ExportColumn] | None:
        return None if value is None else _columns(value)


class ExportResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    destination_id: uuid.UUID
    name: str
    application_ids: list[uuid.UUID]
    streams: list[str]
    schedule: ExportSchedule
    format: ExportFormat
    columns: list[ExportColumn]
    include_data: bool
    state: ExportState
    start_at: datetime
    exported_until: datetime | None
    last_success_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None
    rows_total: int
    bytes_total: int
    files_total: int
    generation: int
    created_at: datetime
    updated_at: datetime


class ExportCapabilities(BaseModel):
    """Whether this installation runs the export worker (EXPORT_WORKER_URL)."""

    available: bool


# ---- internal (export-worker) -------------------------------------------------


class WorkerDestination(BaseModel):
    endpoint_url: str
    region: str
    bucket: str
    prefix: str
    path_style: bool
    access_key_id: str
    secret_access_key: str


class WorkerExport(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    destination_id: uuid.UUID
    application_ids: list[uuid.UUID]
    streams: list[str]
    schedule: ExportSchedule
    state: Literal["active", "failing"]
    start_at: datetime
    exported_until: datetime | None
    generation: int = 0
    format: ExportFormat = "parquet"
    columns: list[ExportColumn] = Field(default_factory=list)
    include_data: bool = True
    # Salt for hashed columns: fixed per export, so a value hashes the same in every file.
    hash_salt: str = ""
    destination: WorkerDestination


class WorkerHold(BaseModel):
    id: uuid.UUID
    # Everything received before this is exported.
    since: datetime


class ExportsSnapshot(BaseModel):
    """Exports the worker runs: active ones, and failing ones it keeps retrying."""

    version: str
    generated_at: datetime
    exports: list[WorkerExport]
    # Running exports the worker cannot run now (unreadable key): retention still waits for them.
    holds: list[WorkerHold] = Field(default_factory=list)


class ExportProgress(BaseModel):
    """One finished window: everything received before ``exported_until`` is in the bucket."""

    exported_until: datetime
    rows: int = Field(ge=0)
    bytes: int = Field(ge=0)
    files: int = Field(ge=0)
    # The snapshot generation the window was exported under; older ones are ignored after a re-export.
    generation: int | None = None


class ExportReexport(BaseModel):
    """Write everything received from ``from_time`` on again (same file names, so files are replaced)."""

    from_time: datetime = Field(alias="from")

    model_config = {"populate_by_name": True}


class ExportFailure(BaseModel):
    error: str = Field(min_length=1, max_length=2000)
