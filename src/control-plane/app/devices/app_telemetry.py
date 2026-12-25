"""App data charts: numbers that applications on a device publish to their own streams.

An application deployed to a device publishes JSON with the SDK (for example
``energy.metrics`` with ``{"soc_percent": 87}``). The data plane keeps the
numeric fields per application, stream and field in ClickHouse
(``app_metrics``) and serves discovery and bucketed series on its internal API.
The control plane only authorizes the request, names the applications and
picks the bucket for the chosen range, like device telemetry.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from app.applications.models import Application
from app.core.exceptions import AppError
from app.dashboards.metrics import describe
from app.devices.telemetry import RANGES, TelemetryRange, TelemetrySeries
from app.ports.data_plane import DataPlaneApi

# One or two segments of A-Z a-z 0-9 _ -, as the data plane stores them.
FIELD = re.compile(r"^[A-Za-z0-9_-]{1,64}(\.[A-Za-z0-9_-]{1,64})?$")
STREAM = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}(\.[a-z0-9][a-z0-9_-]{0,62}){0,7}$")
MAX_FIELDS = 16
# Longest "fields" query value: MAX_FIELDS paths of 64 + "." + 64, comma-separated.
FIELDS_PARAM_MAX = MAX_FIELDS * 129 + MAX_FIELDS - 1
REMOVED_APP = "Removed app"
# Longest window of one download, as the data plane bounds it.
MAX_DOWNLOAD_WINDOW = timedelta(days=31)


class AppMetricInfo(BaseModel):
    name: str  # the field
    label: str
    unit: str
    value: float | None = None  # newest in the range
    at: datetime | None = None


class AppStreamInfo(BaseModel):
    application_id: uuid.UUID
    application: str  # slug the event was sent with
    application_name: str  # current name, or "Removed app"
    stream: str
    fields: list[str]
    metrics: list[AppMetricInfo]  # the same fields, as people read them
    more_fields: int
    last_seen: datetime


class DeviceAppStreamsResponse(BaseModel):
    device_id: uuid.UUID
    range: TelemetryRange
    since: datetime
    streams: list[AppStreamInfo]
    more_streams: int


class DeviceAppTelemetryResponse(BaseModel):
    device_id: uuid.UUID
    application_id: uuid.UUID
    stream: str
    range: TelemetryRange
    start: datetime
    end: datetime
    bucket_seconds: int
    series: list[TelemetrySeries]


def _require(data_plane: DataPlaneApi | None) -> DataPlaneApi:
    if data_plane is None:
        raise AppError(
            "telemetry_unavailable",
            "App data charts need the data API (DATA_PLANE_API_URL and DATA_PLANE_INTERNAL_TOKEN).",
            status_code=503,
        )
    return data_plane


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def list_device_app_streams(
    data_plane: DataPlaneApi | None,
    applications: list[Application],
    *,
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    range_: TelemetryRange,
    now: datetime,
) -> DeviceAppStreamsResponse:
    """Streams and numeric fields the device's applications sent in the range.

    Caller must already have checked that the user may read the device and the
    organization's applications; ``applications`` are those applications.
    """
    api = _require(data_plane)
    window, _ = RANGES[range_]
    since = now.replace(microsecond=0) - window
    body = api.get_device_app_streams(
        organization_id=organization_id, device_id=device_id, params={"since": _iso(since)}
    )
    raw = body.get("streams", [])
    names = {app.id: app.name for app in applications}
    streams = []
    for item in raw:
        try:
            app_id = uuid.UUID(str(item.get("application_id")))
        except ValueError:
            continue
        fields = [str(f) for f in item.get("fields", [])]
        latest = item.get("latest") or [{}] * len(fields)  # absent from an older data plane
        metrics = []
        for field, newest in zip(fields, latest, strict=False):
            label, unit = describe("app", field)
            metrics.append(
                AppMetricInfo(name=field, label=label, unit=unit, value=newest.get("value"), at=newest.get("at"))
            )
        streams.append(
            AppStreamInfo(
                application_id=app_id,
                application=str(item.get("application", "")),
                application_name=names.get(app_id, REMOVED_APP),
                stream=str(item.get("stream", "")),
                fields=fields,
                metrics=metrics,
                more_fields=int(item.get("more_fields", 0)),
                last_seen=item.get("last_seen", since),
            )
        )
    return DeviceAppStreamsResponse(
        device_id=device_id,
        range=range_,
        since=since,
        streams=streams,
        more_streams=int(body.get("more_streams", 0)),
    )


def parse_fields(raw: str) -> list[str]:
    fields = list(dict.fromkeys(f for f in raw.split(",") if f))
    if not fields:
        raise AppError("invalid_fields", "Name at least one field.", status_code=422)
    if len(fields) > MAX_FIELDS:
        raise AppError("invalid_fields", f"At most {MAX_FIELDS} fields per request.", status_code=422)
    for field in fields:
        if not FIELD.fullmatch(field):
            raise AppError(
                "invalid_fields",
                f"{field!r} is not a field: use A-Z a-z 0-9 _ - with at most one '.' for a nested key.",
                status_code=422,
            )
    return fields


def valid_app_stream(stream: str) -> bool:
    """A stream name applications may use: well formed, and not one of the platform's."""
    return len(stream) <= 128 and bool(STREAM.fullmatch(stream)) and stream.split(".")[0] != "meteor"


def _check_stream(stream: str) -> None:
    if not valid_app_stream(stream):
        raise AppError("invalid_stream", f"{stream!r} is not an application stream.", status_code=422)


def get_device_app_telemetry(
    data_plane: DataPlaneApi | None,
    *,
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    application_id: uuid.UUID,
    stream: str,
    fields: list[str],
    range_: TelemetryRange,
    now: datetime,
) -> DeviceAppTelemetryResponse:
    """Bucketed series of fields of one application stream on one device.

    Caller must already have checked that the user may read the device and the
    organization's applications.
    """
    api = _require(data_plane)
    _check_stream(stream)
    window, bucket = RANGES[range_]
    end = now.replace(microsecond=0)
    start = end - window
    body = api.get_device_app_metrics(
        organization_id=organization_id,
        device_id=device_id,
        params={
            "application_id": str(application_id),
            "stream": stream,
            "fields": ",".join(fields),
            "start": _iso(start),
            "end": _iso(end),
            "bucket": bucket,
        },
    )
    return DeviceAppTelemetryResponse(
        device_id=device_id,
        application_id=application_id,
        stream=stream,
        range=range_,
        start=body.get("start", start),
        end=body.get("end", end),
        bucket_seconds=int(body.get("bucket_seconds", 0)),
        series=[TelemetrySeries.model_validate(item) for item in body.get("series", [])],
    )


def _download_window(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime] | None:
    """The chosen start and end in UTC, or None when the request names neither."""
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise AppError("invalid_window", "Give both start and end, or neither.", status_code=422)
    if end <= start:
        raise AppError("invalid_window", "The end must be after the start.", status_code=422)
    if end - start > MAX_DOWNLOAD_WINDOW:
        raise AppError(
            "invalid_window", f"One download covers at most {MAX_DOWNLOAD_WINDOW.days} days.", status_code=422
        )
    return start.astimezone(UTC), end.astimezone(UTC)


def download_device_app_telemetry_csv(
    data_plane: DataPlaneApi | None,
    *,
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    application_id: uuid.UUID,
    stream: str,
    fields: list[str],
    range_: TelemetryRange,
    now: datetime,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[str, Iterator[bytes]]:
    """Raw values of fields of one application stream as CSV: file name and body.

    One row per event: ``time`` (UTC), then one column per field, empty where
    the event did not carry it. The window is ``start`` to ``end`` when given,
    else the same as the chart range. Caller must already have checked that
    the user may read the device and the organization's applications.
    """
    api = _require(data_plane)
    _check_stream(stream)
    stamp = "%Y%m%dT%H%MZ"
    chosen = _download_window(start, end)
    if chosen:
        start, end = chosen
        name = f"{stream}-{start.strftime(stamp)}-{end.strftime(stamp)}.csv"
    else:
        end = now.replace(microsecond=0)
        start = end - RANGES[range_][0]
        name = f"{stream}-{end.strftime(stamp)}-{range_}.csv"
    body = api.open_device_app_metrics_csv(
        organization_id=organization_id,
        device_id=device_id,
        params={
            "application_id": str(application_id),
            "stream": stream,
            "fields": ",".join(fields),
            "start": _iso(start),
            "end": _iso(end),
        },
    )
    return name, body
