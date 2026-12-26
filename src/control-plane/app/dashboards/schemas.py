"""Request and response models for dashboards, their panels and the metric list."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.devices.app_telemetry import FIELD, valid_app_stream
from app.devices.telemetry import TelemetryPoint, TelemetryRange
from app.mqtt.payloads import METRIC_NAME

MAX_PANELS = 30
MAX_PANEL_METRICS = 4
MAX_PANEL_DEVICES = 100

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
PanelType = Literal["line", "number", "table"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MetricRef(_Strict):
    """A device reading (``cpu_percent``) or a field of an application's stream."""

    source: Literal["device", "app"]
    application_id: uuid.UUID | None = None
    stream: str = Field(default="", max_length=128)
    name: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _shape(self) -> MetricRef:
        if self.source == "device":
            if self.application_id is not None or self.stream:
                raise ValueError("a device metric has no application or stream")
            if not METRIC_NAME.match(self.name) or self.name.startswith("_"):
                raise ValueError("name is not a device metric")
            return self
        if self.application_id is None:
            raise ValueError("application_id is required for an app metric")
        if not valid_app_stream(self.stream):
            raise ValueError("stream is not an application stream")
        if not FIELD.fullmatch(self.name):
            raise ValueError("name is not a field")
        return self


class PanelDevices(_Strict):
    """Which devices a panel covers. ``dashboard`` is the one chosen at the top of the page."""

    mode: Literal["dashboard", "devices", "group", "all"] = "dashboard"
    device_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_PANEL_DEVICES)
    device_group_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _shape(self) -> PanelDevices:
        if (self.mode == "devices") != bool(self.device_ids):
            raise ValueError("device_ids goes with mode devices, and needs at least one")
        if (self.mode == "group") != (self.device_group_id is not None):
            raise ValueError("device_group_id goes with mode group")
        self.device_ids = list(dict.fromkeys(self.device_ids))
        return self


class Panel(_Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9-]{1,40}$")
    # Empty: the console names it after its metrics.
    title: str = Field(default="", max_length=120)
    type: PanelType = "line"
    metrics: list[MetricRef] = Field(min_length=1, max_length=MAX_PANEL_METRICS)
    devices: PanelDevices = Field(default_factory=PanelDevices)
    # line: one line for all devices (their average) instead of one line each.
    combine: bool = False
    # table: which device comes first, by the first metric.
    sort: Literal["highest", "lowest"] = "highest"
    # None: the unit guessed from the metric's name.
    unit: str | None = Field(default=None, max_length=16)
    # Columns taken of the two on a wide screen.
    width: Literal[1, 2] = 1

    @model_validator(mode="after")
    def _shape(self) -> Panel:
        if self.type == "number" and len(self.metrics) != 1:
            raise ValueError("a number panel shows one metric")
        return self


class DashboardCreate(_Strict):
    name: Name
    panels: list[Panel] = Field(default_factory=list, max_length=MAX_PANELS)
    default_device_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _unique_panels(self) -> DashboardCreate:
        if len({p.id for p in self.panels}) != len(self.panels):
            raise ValueError("panel ids must be unique")
        return self


class DashboardUpdate(DashboardCreate):
    # The version the edit started from.
    version: int


class DashboardSummary(BaseModel):
    id: uuid.UUID
    name: str
    panel_count: int
    updated_at: datetime
    updated_by_name: str | None


class DashboardResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    panels: list[Panel]
    default_device_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime


class MetricInfo(BaseModel):
    """One metric people can pick, with a name they can read."""

    source: Literal["device", "app"]
    application_id: uuid.UUID | None
    stream: str
    name: str
    label: str
    unit: str
    application_name: str  # "" for device metrics
    devices: int
    last_seen: datetime


class MetricList(BaseModel):
    metrics: list[MetricInfo]
    more: int  # matches left out


class PanelDataRequest(_Strict):
    """A panel, saved or still being edited, and the device chosen on the dashboard."""

    panel: Panel
    device_id: uuid.UUID | None = None
    range: TelemetryRange = "24h"


class PanelMetric(BaseModel):
    label: str
    unit: str
    application_name: str


class PanelSeries(BaseModel):
    metric: int  # index in metrics
    device_id: uuid.UUID | None  # None: all devices combined
    device_name: str
    points: list[TelemetryPoint]


class PanelValue(BaseModel):
    value: float
    at: datetime


class PanelReading(BaseModel):
    """The newest value of one metric on one device, as the data plane answers it."""

    metric: int
    device_id: str
    value: float
    at: datetime


class PanelRow(BaseModel):
    device_id: uuid.UUID
    device_name: str
    values: list[PanelValue | None]  # one per metric


class PanelData(BaseModel):
    range: TelemetryRange
    start: datetime
    end: datetime
    bucket_seconds: int
    metrics: list[PanelMetric]
    # Devices the panel covers, those that reported in the range, and those shown.
    devices_total: int
    devices_reporting: int
    devices_shown: int
    series: list[PanelSeries] = Field(default_factory=list)  # line, and the trend of number
    value: PanelValue | None = None  # number: the newest value, or the devices' average
    rows: list[PanelRow] = Field(default_factory=list)  # table
