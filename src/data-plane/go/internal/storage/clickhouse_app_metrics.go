package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"time"
)

// App metrics in ClickHouse.
//
// A materialized view copies the numeric fields of every application event
// that has a device (the stream does not start with "meteor.", the platform's
// reserved prefix) into app_metrics, one row per field. Fields are top-level
// keys and keys one level down ("phases.l1"); booleans count as 1 and 0;
// strings, arrays and deeper objects stay in events only. Keys must be
// A-Z a-z 0-9 _ -, so a field path is unambiguous; at most AppMetricsMaxFields
// fields of at most AppMetricsMaxFieldLen characters are kept per event, and
// the event itself is never dropped.
//
// Kept apart from device_metrics so two applications using the same stream name
// stay separate, device charts keep scanning agent data only, and app data can
// get its own retention.

const clickhouseAppMetricsDDL = `CREATE TABLE IF NOT EXISTS %s.app_metrics (
	organization_id String,
	device_id       String,
	application_id  String,
	application     LowCardinality(String),
	stream          LowCardinality(String),
	field           String,
	ts              DateTime64(6, 'UTC'),
	event_id        String,
	value           Float64 CODEC(Gorilla, ZSTD(1))
) ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(ts)
ORDER BY (organization_id, device_id, application_id, stream, field, ts, event_id)`

// appMetricsSelect turns events rows into app_metrics rows. %[1]s is the
// database, %[2]s an extra condition, %[3]d the field length cap, %[4]d the
// field count cap.
const appMetricsSelect = `SELECT organization_id, device_id, application_id, application, stream,
		kv.1 AS field, ts, event_id, kv.2 AS value
	FROM %[1]s.events
	ARRAY JOIN arraySlice(arrayFilter(p -> length(p.1) <= %[3]d, arrayConcat(
		arrayMap(k -> (k, if(JSONType(data, k) = 'Bool', toFloat64(JSONExtractBool(data, k)), JSONExtractFloat(data, k))),
			arrayFilter(k -> match(k, '^[A-Za-z0-9_-]+$') AND JSONType(data, k) IN ('Int64', 'UInt64', 'Double', 'Bool'),
				JSONExtractKeys(data))),
		arrayFlatten(arrayMap(k -> arrayMap(
				k2 -> (concat(k, '.', k2), if(JSONType(data, k, k2) = 'Bool', toFloat64(JSONExtractBool(data, k, k2)), JSONExtractFloat(data, k, k2))),
				arrayFilter(k2 -> match(k2, '^[A-Za-z0-9_-]+$') AND JSONType(data, k, k2) IN ('Int64', 'UInt64', 'Double', 'Bool'),
					JSONExtractKeys(data, k))),
			arrayFilter(k -> match(k, '^[A-Za-z0-9_-]+$') AND JSONType(data, k) = 'Object', JSONExtractKeys(data))))
	)), 1, %[4]d) AS kv
	WHERE device_id != '' AND application_id != '' AND stream != 'meteor' AND NOT startsWith(stream, 'meteor.') %[2]s`

func (c *ClickHouse) appMetricsSelect(extra string) string {
	return fmt.Sprintf(appMetricsSelect, c.database, extra, AppMetricsMaxFieldLen, AppMetricsMaxFields)
}

func (c *ClickHouse) ensureAppMetrics(ctx context.Context) error {
	return c.ensureMetricsView(ctx, metricsView{table: "app_metrics", ddl: clickhouseAppMetricsDDL, selectFn: c.appMetricsSelect})
}

// AppStreams lists the streams and fields an application on the device sent
// since q.Since, most recently seen first.
func (c *ClickHouse) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "since": chTime(q.Since)}
	// Enough rows for the caps; the rest is only counted per stream.
	sql := fmt.Sprintf(`SELECT application_id, any(application) AS application, stream, field,
			toUnixTimestamp64Micro(max(ts)) AS last
		FROM %s.app_metrics
		WHERE organization_id = {org:String} AND device_id = {dev:String} AND ts >= {since:DateTime64(6, 'UTC')}
		GROUP BY application_id, stream, field
		ORDER BY last DESC, field
		LIMIT 5000`, c.database)
	var rows []appStreamRow
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			ApplicationID string `json:"application_id"`
			Application   string `json:"application"`
			Stream        string `json:"stream"`
			Field         string `json:"field"`
			Last          int64  `json:"last"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		rows = append(rows, appStreamRow{ApplicationID: r.ApplicationID, Application: r.Application, Stream: r.Stream,
			Field: r.Field, LastSeen: time.UnixMicro(r.Last).UTC()})
		return nil
	})
	if err != nil {
		return AppStreamsResult{}, err
	}
	return groupAppStreams(rows), nil
}

// AppMetrics reads the requested fields of one application stream in one query.
func (c *ClickHouse) AppMetrics(ctx context.Context, q AppMetricsQuery) ([]MetricSeries, error) {
	width := q.Bucket.Microseconds()
	if width < time.Second.Microseconds() {
		return nil, fmt.Errorf("bucket is too small")
	}
	params := map[string]string{
		"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "app": chString(q.ApplicationID),
		"stream": chString(q.Stream), "fields": chArray(q.Fields), "start": chTime(q.Start), "end": chTime(q.End),
	}
	// One sample per event id, as for device metrics: unmerged duplicates must not skew avg and count.
	sql := fmt.Sprintf(`SELECT field AS name, intDiv(toUnixTimestamp64Micro(ts), %d) * %d AS bucket,
			avg(value) AS avg, min(value) AS min, max(value) AS max, count() AS n
		FROM (
			SELECT field, ts, any(value) AS value FROM %s.app_metrics
			WHERE organization_id = {org:String} AND device_id = {dev:String} AND application_id = {app:String}
				AND stream = {stream:String} AND field IN {fields:Array(String)}
				AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}
			GROUP BY field, ts, event_id
		)
		GROUP BY name, bucket ORDER BY name, bucket`, width, width, c.database)
	return c.readSeries(ctx, sql, params)
}
