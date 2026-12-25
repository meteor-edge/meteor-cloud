package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

// Metrics reads all series in one query: a subquery per metric, tagged with the
// metric's index, each on the primary key (organization, device, ...) of its table.
func (c *ClickHouse) Metrics(ctx context.Context, q MetricsQuery) ([]DeviceSeries, error) {
	rolled, err := c.rolledFor(ctx, q.Bucket)
	if err != nil {
		return nil, err
	}
	return c.metrics(ctx, q, rolled)
}

// metrics is Metrics with the watermark given; zero reads raw rows only.
func (c *ClickHouse) metrics(ctx context.Context, q MetricsQuery, rolled time.Time) ([]DeviceSeries, error) {
	width := q.Bucket.Microseconds()
	params := map[string]string{"org": chString(q.OrganizationID),
		"start": chTime(q.Start), "end": chTime(q.End)}
	scope := "organization_id = {org:String} AND " + deviceFilter(params, q.DeviceIDs)
	const window = " AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}"
	from, to, hourly := hourlyRange(q.Start, q.End, q.Bucket, rolled)
	if hourly {
		params["h_from"], params["h_to"] = chTime(from), chTime(to)
	}
	// Copies of a sample that have not merged yet are folded by the inner GROUP BY.
	const sample = `SELECT %d AS m, dev, t, v AS lo, v AS hi, v AS total, toUInt64(1) AS samples
		FROM (SELECT device_id AS dev, ts AS t, any(value) AS v FROM %s WHERE %s GROUP BY %s)`
	var parts []string
	for i, m := range q.Metrics {
		name := fmt.Sprintf("name%d", i)
		params[name] = chString(m.Name)
		if m.Source == MetricSourceApp {
			params[fmt.Sprintf("app%d", i)], params[fmt.Sprintf("stream%d", i)] = chString(m.ApplicationID), chString(m.Stream)
			where := fmt.Sprintf("%s AND application_id = {app%d:String} AND stream = {stream%d:String} AND field = {%s:String}%s", scope, i, i, name, window)
			if q.Combine {
				// Up to thousands of devices, and app metrics have no hourly rows: grouping by
				// sample would hold every one of them in memory. A copy that has not merged yet
				// counts twice in its device's average, which hardly moves it.
				parts = append(parts, fmt.Sprintf(`SELECT %d AS m, device_id AS dev, ts AS t, value AS lo, value AS hi,
					value AS total, toUInt64(1) AS samples FROM %s.app_metrics WHERE %s`, i, c.database, where))
				continue
			}
			parts = append(parts, fmt.Sprintf(sample, i, c.database+".app_metrics", where, "device_id, ts, event_hash"))
			continue
		}
		where := fmt.Sprintf("%s AND name = {%s:String}", scope, name)
		raw := where + window
		if hourly {
			raw += " AND (ts < {h_from:DateTime64(6, 'UTC')} OR ts >= {h_to:DateTime64(6, 'UTC')})"
			parts = append(parts, fmt.Sprintf(`SELECT %d AS m, device_id AS dev, toDateTime64(hour, 6, 'UTC') AS t,
				min_value AS lo, max_value AS hi, sum_value AS total, toUInt64(samples) AS samples
				FROM %s.device_metrics_1h FINAL
				WHERE %s AND hour >= {h_from:DateTime64(6, 'UTC')} AND hour < {h_to:DateTime64(6, 'UTC')}`, i, c.database, where))
		}
		parts = append(parts, fmt.Sprintf(sample, i, c.database+".device_metrics", raw, "device_id, ts"))
	}
	sql := fmt.Sprintf(`SELECT m, dev, intDiv(toUnixTimestamp64Micro(t), %d) * %d AS bucket,
			sum(total) / sum(samples) AS avg, min(lo) AS min, max(hi) AS max, toInt64(sum(samples)) AS n
		FROM (%s) GROUP BY m, dev, bucket`, width, width, strings.Join(parts, " UNION ALL "))
	if q.Combine {
		sql = `SELECT m, '' AS dev, bucket, avg(d.avg) AS avg, min(d.min) AS min, max(d.max) AS max, toInt64(sum(d.n)) AS n
			FROM (` + sql + `) AS d GROUP BY m, bucket`
	}
	out := []DeviceSeries{}
	err := c.query(ctx, sql+" ORDER BY m, dev, bucket", params, func(line []byte) error {
		var r struct {
			M      int     `json:"m"`
			Dev    string  `json:"dev"`
			Bucket int64   `json:"bucket"`
			Avg    float64 `json:"avg"`
			Min    float64 `json:"min"`
			Max    float64 `json:"max"`
			N      int64   `json:"n"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		if last := len(out) - 1; last < 0 || out[last].Metric != r.M || out[last].DeviceID != r.Dev {
			out = append(out, DeviceSeries{Metric: r.M, DeviceID: r.Dev})
		}
		s := &out[len(out)-1]
		s.Points = append(s.Points, MetricPoint{Start: time.UnixMicro(r.Bucket).UTC(), Avg: r.Avg, Min: r.Min, Max: r.Max, Count: r.N})
		return nil
	})
	return out, err
}

// LatestValues reads metric_latest: one row per metric and device, whatever the range.
func (c *ClickHouse) LatestValues(ctx context.Context, q LatestQuery) ([]LatestValue, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "since": chTime(q.Since)}
	devices := deviceFilter(params, q.DeviceIDs)
	var parts []string
	for i, m := range q.Metrics {
		for k, v := range map[string]string{"source": m.Source, "app": m.ApplicationID, "stream": m.Stream, "name": m.Name} {
			params[fmt.Sprintf("%s%d", k, i)] = chString(v)
		}
		parts = append(parts, fmt.Sprintf(`SELECT %[1]d AS m, device_id AS dev, max(last_at) AS at, argMaxMerge(last_value) AS v
			FROM %[2]s.metric_latest
			WHERE organization_id = {org:String} AND source = {source%[1]d:String} AND application_id = {app%[1]d:String}
				AND stream = {stream%[1]d:String} AND name = {name%[1]d:String} AND %[3]s
			GROUP BY device_id HAVING at >= {since:DateTime64(6, 'UTC')}`, i, c.database, devices))
	}
	out := []LatestValue{}
	err := c.query(ctx, "SELECT m, dev, toUnixTimestamp64Micro(at) AS at_us, v FROM ("+strings.Join(parts, " UNION ALL ")+") ORDER BY m, dev",
		params, func(line []byte) error {
			var r struct {
				M    int     `json:"m"`
				Dev  string  `json:"dev"`
				AtUS int64   `json:"at_us"`
				V    float64 `json:"v"`
			}
			if err := json.Unmarshal(line, &r); err != nil {
				return err
			}
			out = append(out, LatestValue{Metric: r.M, DeviceID: r.Dev, Value: r.V, At: time.UnixMicro(r.AtUS).UTC()})
			return nil
		})
	return out, err
}
