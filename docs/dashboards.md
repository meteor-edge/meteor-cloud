# Dashboards

A dashboard shows the numbers a team cares about: readings of the device agent (CPU, memory, temperature) and numbers that apps on devices send with the SDK, together on one page. Every dashboard is shared with the whole organization, but each person sees only the devices they may read.

## Look at a dashboard

**Monitoring → Dashboards** lists them. On a dashboard, choose the device at the top and the time range; both are in the address, so a link you share opens the same view. **Custom** shows whole days of your choice (in your time zone), as far back as [data is kept](data-plane/operations.md#data-retention): by default two years for device readings, 90 days for app data. Device readings older than 30 days are hourly averages. In a past range, number and table panels show the last value of that range. Some panels always show a group or all devices, and say how many devices they leave out.

Each panel has **Create alert**, which opens the rule editor filled in for its first metric, and **Download**, which saves what the panel shows as CSV. **Show data** under a chart lists its values.

## Build one

**New dashboard** starts in one of three ways:

- **From a device**: choose a device and tick what it reports. Every metric becomes a panel that follows the device chosen at the top, so the dashboard works for your other devices too.
- **Device health**: CPU, memory, disk and temperature, ready to use.
- **Empty**: add panels one by one.

A device's **Data** tab lists every metric its apps report, by app, with the newest value. Search for one, or click it for its chart, *Create alert* and *Add to dashboard*. *Create dashboard from this device* starts one with this device's metrics.

**Edit** opens a dashboard for changes; nothing changes for others until **Save**. **Add panel** asks three things and shows a preview with real data:

1. What to show: up to four metrics. The list holds what your devices reported in the last 30 days.
2. For which devices: the one chosen at the top, some you pick, a device group, or all.
3. How it looks: a line over time, one large number, or a table with a row per device.

If someone else saves while you edit, your save is refused and you can load their version.

## Permissions

| Permission | System roles | Allows |
| --- | --- | --- |
| `dashboard.read` | all | Open dashboards and list metrics |
| `dashboard.manage` | owner, admin, operator, developer | Create, change and delete dashboards |

Panel data also needs `device.read`, and `application.read` for app metrics. A member limited to device groups sees only the devices in them, whatever a panel was saved with.

## Requirements

The data API with ClickHouse, as for [device telemetry](data-plane/device-telemetry.md#requirements). Without the data API, panel data and the metric list answer 503 `telemetry_unavailable`; with a data plane on PostgreSQL they answer 501 `data_plane_not_supported`.

## API

All under `/api/v1/organizations/{org}`:

| Call | Does |
| --- | --- |
| `GET /dashboards` | Names, number of panels, last change |
| `POST /dashboards` | Create: `{name, panels, default_device_id?}` |
| `GET`, `PUT`, `DELETE /dashboards/{id}` | `PUT` replaces the dashboard and needs the `version` the edit started from; 409 `dashboard_changed` when someone saved in between |
| `GET /metrics?search=&device_id=&limit=` | Metrics seen in the last 30 days, with a readable label, a unit and the number of devices that report them |
| `GET /metrics/retention` | `{device_days, device_minute_days, app_days}`: days metrics are kept, `null` for forever. Device readings older than `device_minute_days` are hourly |
| `POST /dashboards/panel-data` | What a panel shows, saved or not: `{panel, device_id?, range}` with `range` one of `1h`, `6h`, `24h`, `7d`, `30d`, or `{panel, device_id?, start, end}` with times that name their zone, at most 3660 days apart. An `end` in the future means now |

A panel:

```json
{"id": "motor", "title": "Motor temperature", "type": "line", "width": 1, "unit": null,
 "metrics": [{"source": "app", "application_id": "<uuid>", "stream": "press.metrics", "name": "motor_temp_c"}],
 "devices": {"mode": "dashboard"}, "combine": false, "sort": "highest"}
```

- `type`: `line` (history), `number` (newest value with its trend, one metric) or `table` (newest value per device, first 100 in `sort` order).
- `metrics`: 1 to 4. A device reading is `{"source": "device", "name": "cpu_percent"}`.
- `devices.mode`: `dashboard` (the device chosen at the top of the page, sent as `device_id`), `devices` with `device_ids` (at most 100), `group` with `device_group_id`, or `all`.
- `combine` draws the average of all devices as one line; the band runs from the lowest to the highest device. Without it a panel draws one line per metric and device, at most 8 lines, devices by name; combine them to cover more.
- `unit`: `null` uses the unit guessed from the metric's name (`_c` is °C, `_pct` is %); `""` shows none.
- A group panel's number is the average of the devices' newest values.
- At most 30 panels per dashboard and 200 dashboards per organization. A panel covers at most 5000 devices.
