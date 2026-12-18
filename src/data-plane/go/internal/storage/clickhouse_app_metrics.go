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
// stay separate and device charts keep scanning agent data only. Partitioned by
// week like events: the retention job drops its weeks with the app class.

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
PARTITION BY toMonday(ts)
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

// appBackfillWindow bounds the one-time copy of app events stored before the view existed.
const appBackfillWindow = 30 * 24 * time.Hour

// ensureAppMetrics creates the table and the view right away, so startup never
// waits on history: unlike the single device metrics stream, app events can be
// most of the events table. App events stored before the view (at most
// appBackfillWindow old) are then copied in the background; the copy is recorded
// in app_metrics_backfill and retried at the next start until it has succeeded
// once. Rows copied twice (a restart mid-copy, or the data API and the writer
// both copying) are folded by ReplacingMergeTree and by the read queries.
func (c *ClickHouse) ensureAppMetrics(ctx context.Context) error {
	c.appBackfill = make(chan struct{})
	if err := c.exec(ctx, fmt.Sprintf(clickhouseAppMetricsDDL, c.database), nil, nil); err != nil {
		close(c.appBackfill)
		return err
	}
	if err := c.exec(ctx, "CREATE TABLE IF NOT EXISTS "+c.database+
		".app_metrics_backfill (done_at DateTime64(6, 'UTC')) ENGINE = MergeTree ORDER BY tuple()", nil, nil); err != nil {
		close(c.appBackfill)
		return err
	}
	done := false
	if err := c.query(ctx, "SELECT 1 AS x FROM "+c.database+".app_metrics_backfill LIMIT 1", nil,
		func([]byte) error { done = true; return nil }); err != nil {
		close(c.appBackfill)
		return err
	}
	view := "CREATE MATERIALIZED VIEW IF NOT EXISTS " + c.database + ".app_metrics_mv TO " + c.database + ".app_metrics AS " +
		c.appMetricsSelect("")
	if err := c.exec(ctx, view, nil, nil); err != nil {
		close(c.appBackfill)
		return err
	}
	if done {
		close(c.appBackfill)
		return nil
	}
	// Everything received up to now (plus a margin for clock skew) is copied;
	// later events are captured by the view.
	before := time.Now().Add(time.Minute)
	go func() {
		defer close(c.appBackfill)
		ctx, cancel := context.WithTimeout(context.Background(), time.Hour)
		defer cancel()
		params := map[string]string{"since": chTime(before.Add(-appBackfillWindow)), "before": chTime(before)}
		if err := c.exec(ctx, "INSERT INTO "+c.database+".app_metrics "+c.appMetricsSelect(
			"AND ts >= {since:DateTime64(6, 'UTC')} AND received_at < {before:DateTime64(6, 'UTC')}"), params, nil); err != nil {
			return // retried at the next start
		}
		_ = c.exec(ctx, "INSERT INTO "+c.database+".app_metrics_backfill (done_at) VALUES (now64(6))", nil, nil)
	}()
	return nil
}

// AppStreams lists the streams and fields applications on the device sent
// since q.Since, most recently seen first, with the caps of AppStreamsMax and
// AppStreamFieldsMax; MoreStreams and MoreFields count exactly what was left out.
func (c *ClickHouse) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "since": chTime(q.Since)}
	sql := fmt.Sprintf(`SELECT application_id, any(application) AS application, stream,
			toUnixTimestamp64Micro(max(last)) AS last_us, count() AS n,
			arraySlice(arrayMap(x -> x.2, arraySort(x -> (-toUnixTimestamp64Micro(x.1), x.2), groupArray((last, field)))), 1, %d) AS fields,
			count() OVER () AS total
		FROM (
			SELECT application_id, any(application) AS application, stream, field, max(ts) AS last
			FROM %s.app_metrics
			WHERE organization_id = {org:String} AND device_id = {dev:String} AND ts >= {since:DateTime64(6, 'UTC')}
			GROUP BY application_id, stream, field
		)
		GROUP BY application_id, stream
		ORDER BY last_us DESC, stream, application_id
		LIMIT %d`, AppStreamFieldsMax, c.database, AppStreamsMax)
	res := AppStreamsResult{Streams: []AppStream{}}
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			ApplicationID string   `json:"application_id"`
			Application   string   `json:"application"`
			Stream        string   `json:"stream"`
			LastUS        int64    `json:"last_us"`
			N             int      `json:"n"`
			Fields        []string `json:"fields"`
			Total         int      `json:"total"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		res.Streams = append(res.Streams, AppStream{ApplicationID: r.ApplicationID, Application: r.Application,
			Stream: r.Stream, Fields: r.Fields, MoreFields: r.N - len(r.Fields), LastSeen: time.UnixMicro(r.LastUS).UTC()})
		res.MoreStreams = r.Total - AppStreamsMax
		return nil
	})
	if err != nil {
		return AppStreamsResult{}, err
	}
	if res.MoreStreams < 0 {
		res.MoreStreams = 0
	}
	return res, nil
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
