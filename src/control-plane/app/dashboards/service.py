"""Dashboards, the metrics they can show, and the data behind each panel.

A dashboard is shared with the whole organization, but its data is not: every request
for a panel's data covers only the devices the caller may read. So a panel saved with
devices, a group or an app that are gone, or that the caller can't see, shows less.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.applications.models import Application
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.dashboards.metrics import aggregate_for, describe, known_unit
from app.dashboards.models import Dashboard
from app.dashboards.schemas import (
    DashboardCreate,
    DashboardSummary,
    DashboardUpdate,
    MetricInfo,
    MetricList,
    MetricRef,
    MetricRetention,
    Panel,
    PanelData,
    PanelDataRequest,
    PanelDevice,
    PanelMetric,
    PanelReading,
    PanelRow,
    PanelSeries,
    PanelValue,
)
from app.devices.app_telemetry import REMOVED_APP
from app.devices.models import Device, DeviceGroup
from app.devices.telemetry import RANGES
from app.identity.models import User
from app.ports.data_plane import DataPlaneApi

READ = "dashboard.read"
MANAGE = "dashboard.manage"

MAX_DASHBOARDS = 200  # per organization
MAX_DEVICES = 5000  # per panel or metric list, as the data plane bounds it
MAX_LINES = 8  # per panel: more can't be told apart
MAX_ROWS = 100
CATALOG_WINDOW = timedelta(days=30)
# History keeps one disk sample per UTC day, so the newest may be this old.
DISK_SAMPLE_AGE = timedelta(hours=25)


# Bucket sizes for a window of any length: the first that gives at most MAX_POINTS points.
_BUCKETS = ("1m", "5m", "15m", "30m", "1h", "2h", "6h", "12h", "1d")
MAX_POINTS = 180
_UNIT = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}


def _bucket_for(window: timedelta) -> str:
    for bucket in _BUCKETS:
        if window <= MAX_POINTS * int(bucket[:-1]) * _UNIT[bucket[-1]]:
            return bucket
    return f"{-(-window // (MAX_POINTS * timedelta(days=1)))}d"


def _window(request: PanelDataRequest) -> tuple[datetime, datetime, str]:
    """Start, end and bucket size of a panel's data."""
    now = datetime.now(UTC).replace(microsecond=0)
    if request.start is None or request.end is None:
        window, bucket = RANGES[request.range or "24h"]
        return now - window, now, bucket
    start, end = request.start.astimezone(UTC), min(request.end.astimezone(UTC), now)
    if end <= start:
        raise ValidationAppError("range_in_future", "Choose a start in the past.")
    return start, end, _bucket_for(end - start)


_COMBINE = {"average": lambda values: sum(values) / len(values), "highest": max, "lowest": min, "total": sum}


def _combined(point: dict[str, Any], aggregate: str | None) -> dict[str, Any]:
    """A point of several devices, with the asked value as its line. Only an average has a band."""
    if aggregate in (None, "average"):
        return point
    value = {
        "highest": point["max"],
        "lowest": point["min"],
        "total": point["avg"] * point.get("devices", 1),
    }[aggregate]
    return {**point, "avg": value, "min": value, "max": value}


def _reaches_back(metric: MetricRef, start: datetime, end: datetime) -> datetime:
    """The oldest moment from which a newest value still counts as current."""
    if metric.source == "device" and metric.name.startswith("disk_"):
        return min(start, end - DISK_SAMPLE_AGE)
    return start


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _wire(metrics: list[MetricRef]) -> list[dict[str, str]]:
    return [
        {
            "source": m.source,
            "application_id": str(m.application_id) if m.application_id else "",
            "stream": m.stream,
            "name": m.name,
        }
        for m in metrics
    ]


def _tell_apart(refs: list[MetricRef], metrics: list[PanelMetric]) -> None:
    """Metrics of a panel with the same label also get the name of their app, and of their stream if needed."""

    def repeated() -> list[int]:
        labels = [m.label for m in metrics]
        return [i for i, label in enumerate(labels) if labels.count(label) > 1]

    for i in repeated():
        metrics[i].label += f" ({metrics[i].application_name or 'device'})"
    for i in repeated():
        metrics[i].label += f" {refs[i].stream}"
    for i in repeated():
        metrics[i].label += f" {refs[i].name}"


class DashboardService:
    def __init__(self, session: Session, *, data_plane: DataPlaneApi | None) -> None:
        self.session = session
        self.data_plane = data_plane
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    # ---- helpers --------------------------------------------------------

    def _authorize(self, actor: User, organization_id: uuid.UUID, permission: str):
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, permission)
        return membership

    def _dashboard(self, organization_id: uuid.UUID, dashboard_id: uuid.UUID, *, lock: bool = False) -> Dashboard:
        row = self.session.get(Dashboard, dashboard_id, with_for_update=lock)
        if row is None or row.organization_id != organization_id:
            raise NotFoundError("dashboard_not_found", "Dashboard was not found.")
        return row

    def _api(self) -> DataPlaneApi:
        if self.data_plane is None:
            raise AppError(
                "telemetry_unavailable",
                "Dashboards need the data API (DATA_PLANE_API_URL and DATA_PLANE_INTERNAL_TOKEN).",
                status_code=503,
            )
        return self.data_plane

    def _readable_devices(self, membership):
        """SELECT of the devices the member may read; callers add columns, filters and limits."""
        self.authz.require_role_permission(membership, "device.read")
        statement = select(Device.id, Device.name).where(Device.organization_id == membership.organization_id)
        scope = self.authz.scope_for(membership)
        if scope.mode == "device_groups":
            statement = statement.where(Device.device_group_id.in_(scope.device_group_ids))
        return statement

    def _app_names(self, organization_id: uuid.UUID) -> dict[uuid.UUID, str]:
        rows = self.session.execute(
            select(Application.id, Application.name).where(Application.organization_id == organization_id)
        )
        return {app_id: name for app_id, name in rows}

    # ---- dashboards -----------------------------------------------------

    def list_dashboards(self, *, actor: User, organization_id: uuid.UUID) -> list[DashboardSummary]:
        self._authorize(actor, organization_id, READ)
        rows = self.session.execute(
            select(Dashboard, User.full_name)
            .outerjoin(User, User.id == Dashboard.updated_by_user_id)
            .where(Dashboard.organization_id == organization_id)
            .order_by(func.lower(Dashboard.name), Dashboard.id)
        )
        return [
            DashboardSummary(
                id=row.id,
                name=row.name,
                panel_count=len(row.panels),
                updated_at=row.updated_at,
                updated_by_name=name,
            )
            for row, name in rows
        ]

    def get_dashboard(self, *, actor: User, organization_id: uuid.UUID, dashboard_id: uuid.UUID) -> Dashboard:
        self._authorize(actor, organization_id, READ)
        return self._dashboard(organization_id, dashboard_id)

    def _values(self, membership, payload: DashboardCreate) -> dict[str, Any]:
        device_id = payload.default_device_id
        if device_id is not None:
            readable = self._readable_devices(membership).where(Device.id == device_id)
            if self.session.execute(readable).first() is None:
                raise ValidationAppError("invalid_device", "The device to show first was not found.")
        if payload.default_device_group_id is not None:
            self._group(membership, payload.default_device_group_id)
        return {
            "name": payload.name,
            "panels": [panel.model_dump(mode="json") for panel in payload.panels],
            "default_device_id": device_id,
            "default_device_group_id": payload.default_device_group_id,
            "default_all_devices": payload.default_all_devices,
        }

    def _group(self, membership, group_id: uuid.UUID) -> DeviceGroup:
        group = self.session.get(DeviceGroup, group_id)
        if group is None or group.organization_id != membership.organization_id:
            raise NotFoundError("device_group_not_found", "This device group no longer exists.")
        if not self.authz.allows_device_group(membership, group.id):
            raise ForbiddenError("device_group_outside_scope", "You don't have access to this device group.")
        return group

    def create_dashboard(self, *, actor: User, organization_id: uuid.UUID, payload: DashboardCreate) -> Dashboard:
        membership = self._authorize(actor, organization_id, MANAGE)
        # Until commit, so that two dashboards created at once can't both be the last one allowed.
        self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"dashboards:{organization_id}", 0)))
        )
        count = self.session.scalar(
            select(func.count()).select_from(Dashboard).where(Dashboard.organization_id == organization_id)
        )
        if (count or 0) >= MAX_DASHBOARDS:
            raise ConflictError("too_many_dashboards", f"An organization has at most {MAX_DASHBOARDS} dashboards.")
        row = Dashboard(
            organization_id=organization_id,
            created_by_user_id=actor.id,
            updated_by_user_id=actor.id,
            **self._values(membership, payload),
        )
        self.session.add(row)
        self.session.flush()
        self._record(actor, row, "dashboard.create")
        self.session.commit()
        return row

    def update_dashboard(
        self, *, actor: User, organization_id: uuid.UUID, dashboard_id: uuid.UUID, payload: DashboardUpdate
    ) -> Dashboard:
        membership = self._authorize(actor, organization_id, MANAGE)
        row = self._dashboard(organization_id, dashboard_id, lock=True)
        if row.version != payload.version:
            raise ConflictError(
                "dashboard_changed", "Someone else changed this dashboard meanwhile. Reload it and try again."
            )
        # A default device or group this member can't see stays as it is, unless they pick another.
        kept = [
            key
            for key in ("default_device_id", "default_device_group_id")
            if getattr(payload, key) == getattr(row, key)
        ]
        values = self._values(membership, payload.model_copy(update=dict.fromkeys(kept)))
        for key in kept:
            del values[key]
        for key, value in values.items():
            setattr(row, key, value)
        row.version += 1
        row.updated_by_user_id = actor.id
        self._record(actor, row, "dashboard.update")
        self.session.commit()
        return row

    def delete_dashboard(self, *, actor: User, organization_id: uuid.UUID, dashboard_id: uuid.UUID) -> None:
        self._authorize(actor, organization_id, MANAGE)
        row = self._dashboard(organization_id, dashboard_id)
        self._record(actor, row, "dashboard.delete")
        self.session.delete(row)
        self.session.commit()

    def _record(self, actor: User, row: Dashboard, action: str) -> None:
        self.audit.record(
            action=action,
            resource_type="dashboard",
            actor=actor,
            organization_id=row.organization_id,
            resource_id=row.id,
            metadata={"name": row.name, "panels": len(row.panels)},
        )

    # ---- metrics --------------------------------------------------------

    def list_metrics(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        search: str = "",
        device_id: uuid.UUID | None = None,
        device_group_id: uuid.UUID | None = None,
        source: str | None = None,
        application_id: uuid.UUID | None = None,
        limit: int = 100,
    ) -> MetricList:
        """Metrics the caller's devices reported lately, those on most devices first.

        The search covers what people see (labels, app names) as well as raw names.
        """
        membership = self._authorize(actor, organization_id, READ)
        api = self._api()
        statement = self._readable_devices(membership).order_by(Device.name, Device.id).limit(MAX_DEVICES + 1)
        if device_id is not None:
            statement = statement.where(Device.id == device_id)
        if device_group_id is not None:
            self._group(membership, device_group_id)
            statement = statement.where(Device.device_group_id == device_group_id)
        ids = [str(row.id) for row in self.session.execute(statement)]
        if device_id is not None and not ids:
            raise NotFoundError("device_not_found", "Device was not found.")
        body: dict[str, Any] = {"since": _iso(datetime.now(UTC).replace(microsecond=0) - CATALOG_WINDOW)}
        if (
            len(ids) <= MAX_DEVICES
            or device_group_id is not None
            or self.authz.scope_for(membership).mode == "device_groups"
        ):
            body["device_ids"] = ids[:MAX_DEVICES]
        see_apps = self.authz.has_permission(membership, "application.read")
        # Asked for there, so that others do not fill the answer.
        if wanted := source or (None if see_apps else "device"):
            body["source"] = wanted
        if application_id is not None:
            body["application_id"] = str(application_id)
        apps = self._app_names(organization_id) if see_apps else {}
        terms = [t for t in search.lower().replace("_", " ").split() if t]

        def matching(answer: dict[str, Any]) -> list[MetricInfo]:
            found = []
            for item in answer.get("metrics", []):
                info = self._metric_info(item, apps)
                if info is None or (info.source == "app" and not see_apps):
                    continue
                if source not in (None, info.source) or application_id not in (None, info.application_id):
                    continue
                text = f"{info.label} {info.name} {info.stream} {info.application_name} {item.get('application', '')}"
                if all(t in text.lower().replace("_", " ") for t in terms):
                    found.append(info)
            return found

        self.session.commit()  # no database connection held while the data plane answers
        answer = api.metric_catalog(organization_id=organization_id, body=body)
        metrics = matching(answer)
        if terms and answer.get("more"):
            # Too many metrics for one answer: let the data plane search the raw names too.
            narrowed = matching(api.metric_catalog(organization_id=organization_id, body={**body, "search": search}))
            seen = {(m.source, m.application_id, m.stream, m.name) for m in metrics}
            metrics += [m for m in narrowed if (m.source, m.application_id, m.stream, m.name) not in seen]
        more = max(0, len(metrics) - limit) + (0 if terms else int(answer.get("more", 0)))
        return MetricList(metrics=metrics[:limit], more=more)

    def metric_retention(self, *, actor: User, organization_id: uuid.UUID) -> MetricRetention:
        """How far back a panel can reach, for the date pickers."""
        self._authorize(actor, organization_id, READ)
        api = self._api()
        self.session.commit()  # no database connection held while the data plane answers
        return MetricRetention(**{kind: days or None for kind, days in api.metric_retention().items()})

    @staticmethod
    def _metric_info(item: dict[str, Any], apps: dict[uuid.UUID, str]) -> MetricInfo | None:
        try:
            ref = MetricRef(
                source=item["source"],
                application_id=item.get("application_id") or None,
                stream=item.get("stream", ""),
                name=item["name"],
            )
        except (KeyError, ValueError):
            return None  # stored, but not something a panel can name
        label, unit = describe(ref.source, ref.name)
        return MetricInfo(
            **ref.model_dump(),
            label=label,
            unit=unit,
            application_name=apps.get(ref.application_id, REMOVED_APP) if ref.application_id else "",
            devices=int(item.get("devices", 0)),
            last_seen=item["last_seen"],
        )

    # ---- panel data -----------------------------------------------------

    def _panel_devices(self, membership, request: PanelDataRequest) -> tuple[dict[str, str], int]:
        """id -> name of the devices the panel covers and the caller may read (by name), and their number."""
        statement = self._readable_devices(membership)
        devices = request.panel.devices
        group_id = devices.device_group_id
        if devices.mode == "dashboard":
            group_id = request.device_group_id
            if request.device_id is not None:
                statement = statement.where(Device.id == request.device_id)
            elif group_id is None and not request.all_devices:
                raise ValidationAppError("device_required", "Choose a device or a group to show.")
        elif devices.mode == "devices":
            statement = statement.where(Device.id.in_(devices.device_ids))
        if group_id is not None:
            self._group(membership, group_id)
            statement = statement.where(Device.device_group_id == group_id)
        total = self.session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        rows = self.session.execute(statement.order_by(func.lower(Device.name), Device.id).limit(MAX_DEVICES))
        return {str(row.id): row.name for row in rows}, total

    def panel_data(self, *, actor: User, organization_id: uuid.UUID, request: PanelDataRequest) -> PanelData:
        membership = self._authorize(actor, organization_id, READ)
        panel = request.panel
        if any(m.source == "app" for m in panel.metrics):
            self.authz.require(membership, "application.read")
        names, total = self._panel_devices(membership, request)
        api = self._api()

        start, end, bucket = _window(request)
        apps = self._app_names(organization_id)
        metrics = []
        for m in panel.metrics:
            label, unit = describe(m.source, m.name)
            metrics.append(
                PanelMetric(
                    label=label,
                    unit=unit if panel.unit is None else panel.unit,
                    base_unit=known_unit(panel.unit) or unit or panel.unit or "",
                    application_name=apps.get(m.application_id, REMOVED_APP) if m.application_id else "",
                )
            )
        _tell_apart(panel.metrics, metrics)
        # No database connection held while the data plane answers: a page asks for many panels at once.
        self.session.commit()
        wire = _wire(panel.metrics)
        since = [_reaches_back(m, start, end) for m in panel.metrics]
        found = self._latest_values(api, organization_id, request, list(names), min(since), end)
        values = [v for v in found if v.device_id in names and v.at >= since[v.metric]]
        reporting = {v.device_id for v in values}
        for v in values:
            metrics[v.metric].devices += 1
        data = PanelData(
            range=request.range,
            start=start,
            end=end,
            bucket_seconds=0,
            metrics=metrics,
            devices_total=total,
            devices_reporting=len(reporting),
            devices_shown=len(reporting),
        )
        if not reporting:
            return data
        if panel.type == "table":
            data.rows = self._rows(panel, names, values)
            data.devices_shown = len(data.rows)
            return data

        several = len(reporting) > 1
        together = panel.combine or panel.devices.mode == "dashboard" or request.show is not None
        combine = several and (panel.type == "number" or (together and request.show != "each"))
        if several:
            asked = panel.aggregate if request.show in (None, "each") else request.show
            self._summarize(metrics, names, values, asked if combine else None, combine)
        shown = [d for d in names if d in reporting]  # keeps the order by name
        lines = MAX_LINES // len(panel.metrics)
        if not combine and len(shown) > lines:
            # The ones that stand out, not the first of the alphabet.
            first = {str(row.device_id) for row in self._rows(panel, names, values)[:lines]}
            shown = [d for d in shown if d in first]
        if not combine:
            data.devices_shown = len(shown)
        try:
            answer = api.metrics_query(
                organization_id=organization_id,
                body={
                    # Combined: also those that went quiet just before the start still count there.
                    "device_ids": list(names) if combine else shown,
                    "metrics": wire,
                    "start": _iso(start),
                    "end": _iso(end),
                    "bucket": bucket,
                    "combine": combine,
                },
            )
        except AppError:
            if panel.type != "number":
                raise
            answer = {}  # the number itself is known: show it without its trend
        data.bucket_seconds = int(answer.get("bucket_seconds", 0))
        for item in answer.get("series", []):
            device = item.get("device_id") or None
            points = item.get("points", [])
            if device is None:
                points = [_combined(p, metrics[item["metric"]].aggregate) for p in points]
            data.series.append(
                PanelSeries(
                    metric=item["metric"],
                    device_id=device,
                    device_name=names.get(device, "") if device else "",
                    points=points,
                )
            )
        place = {device: i for i, device in enumerate(names)}  # by name
        data.series.sort(key=lambda s: (s.metric, place.get(str(s.device_id), 0)))
        if panel.type == "number":
            data.value = PanelValue(
                value=_COMBINE[metrics[0].aggregate or "average"]([v.value for v in values]),
                at=max(v.at for v in values),
            )
        return data

    @staticmethod
    def _summarize(
        metrics: list[PanelMetric],
        names: dict[str, str],
        values: list[PanelReading],
        asked: str | None,
        combine: bool,
    ) -> None:
        """Say how each metric is combined, and which devices are at its ends."""
        for i, metric in enumerate(metrics):
            if combine:
                metric.aggregate = aggregate_for(metric.base_unit, asked)
            mine = sorted((v for v in values if v.metric == i), key=lambda v: (v.value, names[v.device_id].lower()))
            if len(mine) > 1:
                metric.lowest, metric.highest = (
                    PanelDevice(device_id=uuid.UUID(v.device_id), device_name=names[v.device_id], value=v.value)
                    for v in (mine[0], mine[-1])
                )

    @staticmethod
    def _latest_values(
        api: DataPlaneApi,
        organization_id: uuid.UUID,
        request: PanelDataRequest,
        devices: list[str],
        since: datetime,
        end: datetime,
    ) -> list[PanelReading]:
        metrics = request.panel.metrics

        def read(device_ids: list[str], which: list[int], **until: str) -> list[PanelReading]:
            answer = api.metrics_latest(
                organization_id=organization_id,
                body={
                    "device_ids": device_ids,
                    "metrics": _wire([metrics[i] for i in which]),
                    "since": _iso(since),
                    **until,
                },
            )
            return [PanelReading(**{**v, "metric": which[v["metric"]]}) for v in answer.get("values", [])]

        everything = list(range(len(metrics)))
        if request.end is not None and end == request.end:  # in the past, where the newest value is not today's
            return read(devices, everything, until=_iso(end))
        values = read(devices, everything)
        if request.range is None:
            # The list of newest values forgets a device's readings long before its history does.
            own = [i for i in everything if metrics[i].source == "device"]
            known = {(v.device_id, v.metric) for v in values}
            silent = [d for d in devices if any((d, i) not in known for i in own)]
            if silent:
                older = read(silent, own, until=_iso(end))
                values += [v for v in older if (v.device_id, v.metric) not in known]
        return values

    @staticmethod
    def _rows(panel: Panel, names: dict[str, str], values: list[PanelReading]) -> list[PanelRow]:
        cells: dict[str, list[PanelValue | None]] = {}
        for v in values:
            row = cells.setdefault(v.device_id, [None] * len(panel.metrics))
            row[v.metric] = PanelValue(value=v.value, at=v.at)

        def order(device_id: str) -> tuple[bool, float, str]:
            first = cells[device_id][0]
            if first is None:
                return True, 0.0, names[device_id].lower()  # devices without the first metric go last
            return False, first.value if panel.sort == "lowest" else -first.value, names[device_id].lower()

        return [
            PanelRow(device_id=uuid.UUID(d), device_name=names[d], values=cells[d])
            for d in sorted(cells, key=order)[:MAX_ROWS]
        ]
