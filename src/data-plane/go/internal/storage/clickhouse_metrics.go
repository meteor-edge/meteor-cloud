package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// Device metrics in ClickHouse.
//
// The agent publishes one JSON object per minute on devices/<id>/metrics, for
// example {"cpu_percent": 12.5, "memory_percent": 40.1, "disk_percent": 71.0,
// "temperature_c": 48.2}. device-ingest puts it on JetStream and the ClickHouse
// writer stores it in the events table like every other event. A materialized view
// then copies every numeric top-level key into device_metrics, one row per key, so
// charts read a narrow table sorted by device and metric instead of parsing JSON.
// New keys sent by a newer agent appear without a schema change.
//
// ReplacingMergeTree on (organization, device, metric, time) folds duplicates
// (a redelivered snapshot has the same time). Until a merge has run, the chart
// query folds them itself (one sample per time), so avg and count are not skewed.
// The table definition is in clickhouse_schema.go.

const (
	// About 20 system keys plus up to 20 apps with 6 keys each (agent 0.3.4).
	deviceMetricsMaxKeys   = 160
	deviceMetricsMaxKeyLen = 64
)

// deviceMetricsSelect turns events rows into device_metrics rows. %[1]s is the
// database; %[2]s is an extra condition.
// SnapshotMetric is the row device_metrics gets for every snapshot (value 1),
// whatever keys the snapshot holds: Devices online counts devices by it.
const SnapshotMetric = "_snapshot"

const deviceMetricsSelect = `SELECT organization_id, device_id, k AS name, ts,
		if(k = '` + SnapshotMetric + `', 1, JSONExtractFloat(data, k)) AS value
	FROM %[1]s.events
	ARRAY JOIN arrayConcat(['` + SnapshotMetric + `'], arraySlice(arrayFilter(x -> x != '` + SnapshotMetric + `' AND length(x) <= %[3]d
		AND JSONType(data, x) IN ('Int64', 'UInt64', 'Double'), JSONExtractKeys(data)), 1, %[4]d)) AS k
	WHERE stream = '` + DeviceMetricsStream + `' AND device_id != '' %[2]s`

func (c *ClickHouse) deviceMetricsSelect(extra string) string {
	return fmt.Sprintf(deviceMetricsSelect, c.database, extra, deviceMetricsMaxKeyLen, deviceMetricsMaxKeys)
}

// DeviceMetrics reads all requested metrics of one device in one query.
func (c *ClickHouse) DeviceMetrics(ctx context.Context, q DeviceMetricsQuery) ([]MetricSeries, error) {
	width := q.Bucket.Microseconds()
	if width < time.Second.Microseconds() {
		return nil, fmt.Errorf("bucket is too small")
	}
	params := map[string]string{
		"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "names": chArray(q.Names),
		"start": chTime(q.Start), "end": chTime(q.End),
	}
	// The inner query keeps one sample per time: duplicates that have not merged
	// yet would otherwise skew avg and count.
	sql := fmt.Sprintf(`SELECT name, intDiv(toUnixTimestamp64Micro(ts), %d) * %d AS bucket,
			avg(value) AS avg, min(value) AS min, max(value) AS max, count() AS n
		FROM (
			SELECT name, ts, any(value) AS value FROM %s.device_metrics
			WHERE organization_id = {org:String} AND device_id = {dev:String} AND name IN {names:Array(String)}
				AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}
			GROUP BY name, ts
		)
		GROUP BY name, bucket ORDER BY name, bucket`, width, width, c.database)
	index := map[string]int{}
	var out []MetricSeries
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			Name   string  `json:"name"`
			Bucket int64   `json:"bucket"`
			Avg    float64 `json:"avg"`
			Min    float64 `json:"min"`
			Max    float64 `json:"max"`
			N      int64   `json:"n"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		i, ok := index[r.Name]
		if !ok {
			i = len(out)
			index[r.Name] = i
			out = append(out, MetricSeries{Name: r.Name})
		}
		out[i].Points = append(out[i].Points, MetricPoint{Start: time.UnixMicro(r.Bucket).UTC(), Avg: r.Avg, Min: r.Min, Max: r.Max, Count: r.N})
		return nil
	})
	return out, err
}

// CountDevices counts distinct devices per bucket in one query. Over the metrics
// stream it reads device_metrics, which is kept longer than the metric snapshots
// in events.
func (c *ClickHouse) CountDevices(ctx context.Context, q Query, bucket time.Duration) ([]DeviceCount, error) {
	width := bucket.Microseconds()
	if width < time.Second.Microseconds() {
		return nil, fmt.Errorf("bucket is too small")
	}
	params := map[string]string{}
	table, where := "events", ""
	if q.Stream == DeviceMetricsStream && q.Kind == "" && q.Application == "" && q.Contains == "" && len(q.Filter) == 0 {
		conds := []string{"organization_id = {org:String}", "name = {name:String}"}
		params["org"], params["name"] = chString(q.OrganizationID), SnapshotMetric
		if q.DeviceID != "" {
			conds, params["dev"] = append(conds, "device_id = {dev:String}"), chString(q.DeviceID)
		}
		if !q.Start.IsZero() {
			conds, params["start"] = append(conds, "ts >= {start:DateTime64(6, 'UTC')}"), chTime(q.Start)
		}
		if !q.End.IsZero() {
			conds, params["end"] = append(conds, "ts < {end:DateTime64(6, 'UTC')}"), chTime(q.End)
		}
		table, where = "device_metrics", strings.Join(conds, " AND ")
	} else {
		var err error
		if where, err = c.where(&q, params); err != nil {
			return nil, err
		}
	}
	sql := fmt.Sprintf(`SELECT intDiv(toUnixTimestamp64Micro(ts), %d) * %d AS bucket, uniqExact(device_id) AS n
		FROM %s.%s WHERE %s AND device_id != '' GROUP BY bucket ORDER BY bucket`, width, width, c.database, table, where)
	var out []DeviceCount
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			Bucket int64 `json:"bucket"`
			N      int64 `json:"n"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		out = append(out, DeviceCount{Start: time.UnixMicro(r.Bucket).UTC(), Devices: r.N})
		return nil
	})
	return out, err
}
