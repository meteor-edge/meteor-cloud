"""Request and response models for dashboards, their panels and the metric list."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.devices.app_telemetry import FIELD, valid_app_stream
from app.devices.telemetry import TelemetryPoint, TelemetryRange
from app.mqtt.payloads import METRIC_NAME

MAX_PANELS = 30
MAX_PANEL_METRICS = 4
MAX_PANEL_DEVICES = 100
MAX_WINDOW = timedelta(days=3660)  # of a chosen range

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
PanelType = Literal["line", "number", "table"]
# How several devices become one value.
Aggregate = Literal["average", "highest", "lowest", "total"]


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
    """Which devices a panel covers. ``dashboard`` is what is chosen at the top of the page: a device,
    a group or all devices."""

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
    # line: one line for all devices instead of one line each. A panel that follows the
    # dashboard is always one line for a group, unless the person asks for each device.
    combine: bool = False
    # What that line and a number say of several devices. None: what suits the metric.
    aggregate: Aggregate | None = None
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
    # What the dashboard opens on: a device, a group or all devices.
    default_device_id: uuid.UUID | None = None
    default_device_group_id: uuid.UUID | None = None
    default_all_devices: bool = False

    @model_validator(mode="after")
    def _one_default(self) -> DashboardCreate:
        if (self.default_device_id, self.default_device_group_id).count(None) + (not self.default_all_devices) < 2:
            raise ValueError("a dashboard opens on a device, a group or all devices, not several of them")
        return self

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
    default_device_group_id: uuid.UUID | None
    default_all_devices: bool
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
    """A panel, saved or still being edited, and what is chosen on the dashboard."""

    panel: Panel
    # For a panel that follows the dashboard: one of these.
    device_id: uuid.UUID | None = None
    device_group_id: uuid.UUID | None = None
    all_devices: bool = False
    # How to show several devices, instead of what the panel says.
    show: Aggregate | Literal["each"] | None = None
    # Either a range that ends now, or a start and an end. Neither: the last 24 hours.
    range: TelemetryRange | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None

    @model_validator(mode="after")
    def _one_choice(self) -> PanelDataRequest:
        if (self.device_id, self.device_group_id).count(None) + (not self.all_devices) < 2:
            raise ValueError("send one of device_id, device_group_id and all_devices")
        return self

    @model_validator(mode="after")
    def _one_window(self) -> PanelDataRequest:
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end go together")
        if self.start is None or self.end is None:
            self.range = self.range or "24h"
        elif self.range is not None:
            raise ValueError("send a range, or a start and an end")
        elif self.end <= self.start:
            raise ValueError("end must be after start")
        elif self.end - self.start > MAX_WINDOW:
            raise ValueError(f"start and end are at most {MAX_WINDOW.days} days apart")
        return self


class MetricRetention(BaseModel):
    """Days metrics are kept; None is forever."""

    device_days: int | None
    # Older device readings are summaries of an hour.
    device_minute_days: int | None
    app_days: int | None


class PanelDevice(BaseModel):
    device_id: uuid.UUID
    device_name: str
    value: float


class PanelMetric(BaseModel):
    label: str
    unit: str
    # The unit as far as it is known, whatever the panel shows: decides what may be added up or share an axis.
    base_unit: str = ""
    application_name: str
    devices: int = 0  # with a value of this metric
    # Several devices as one: how, and the devices with the highest and the lowest newest value.
    aggregate: Aggregate | None = None
    highest: PanelDevice | None = None
    lowest: PanelDevice | None = None


class PanelPoint(TelemetryPoint):
    devices: int | None = None  # several as one: how many count here, quiet ones too


class PanelSeries(BaseModel):
    metric: int  # index in metrics
    device_id: uuid.UUID | None  # None: all devices combined
    device_name: str
    points: list[PanelPoint]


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
    range: TelemetryRange | None  # None: a start and an end were asked for
    start: datetime
    end: datetime
    bucket_seconds: int
    metrics: list[PanelMetric]
    # Devices the panel covers, those that reported in the range, and those shown.
    devices_total: int
    devices_reporting: int
    devices_shown: int
    series: list[PanelSeries] = Field(default_factory=list)  # line, and the trend of number
    value: PanelValue | None = None  # number: the newest value, or the devices' combined
    rows: list[PanelRow] = Field(default_factory=list)  # table
