package storage

import (
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"time"
)

// holdFor is how long a device that has gone quiet still counts, with its last values, in
// a combined series. Devices report at their own pace: without this a total would add up
// only the devices that happened to report in each bucket, and drop in one that has just begun.
const holdFor = time.Hour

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
	firstBucket, held := q.Start.UnixMicro()/width*width, max(1, holdFor.Microseconds()/width)
	if q.Combine {
		// Values from before the window that still count at its start.
		q.Start = time.UnixMicro(firstBucket - held*width).UTC()
	}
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
			sum(total) / sum(samples) AS avg, min(lo) AS min, max(hi) AS max, toInt64(sum(samples)) AS n, toInt64(0) AS devices
		FROM (%s) GROUP BY m, dev, bucket`, width, width, strings.Join(parts, " UNION ALL "))
	if q.Combine {
		// Each device's bucket is repeated until its next one, at most held times.
		sql = fmt.Sprintf(`SELECT m, '' AS dev, b AS bucket, avg(h.avg) AS avg, min(h.min) AS min, max(h.max) AS max,
				toInt64(sum(if(b = h.bucket, h.n, 0))) AS n, toInt64(count()) AS devices
			FROM (SELECT m, bucket, avg, min, max, n, arrayJoin(range(bucket, until, %[2]d)) AS b
				FROM (SELECT d.*, least(d.bucket + %[3]d, %[4]d, leadInFrame(d.bucket, 1, toInt64(%[4]d)) OVER
						(PARTITION BY d.m, d.dev ORDER BY d.bucket ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)) AS until
					FROM (%[1]s) AS d)) AS h
			WHERE b >= %[5]d GROUP BY m, b`, sql, width, (held+1)*width, q.End.UnixMicro(), firstBucket)
	}
	out := []DeviceSeries{}
	err := c.query(ctx, sql+" ORDER BY m, dev, bucket", params, func(line []byte) error {
		var r struct {
			M       int     `json:"m"`
			Dev     string  `json:"dev"`
			Bucket  int64   `json:"bucket"`
			Avg     float64 `json:"avg"`
			Min     float64 `json:"min"`
			Max     float64 `json:"max"`
			N       int64   `json:"n"`
			Devices int64   `json:"devices"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		if last := len(out) - 1; last < 0 || out[last].Metric != r.M || out[last].DeviceID != r.Dev {
			out = append(out, DeviceSeries{Metric: r.M, DeviceID: r.Dev})
		}
		s := &out[len(out)-1]
		s.Points = append(s.Points, MetricPoint{Start: time.UnixMicro(r.Bucket).UTC(), Avg: r.Avg, Min: r.Min, Max: r.Max, Count: r.N, Devices: r.Devices})
		return nil
	})
	return out, err
}

// LatestValues reads metric_latest (one row per metric and device, whatever the
// range), or the history when the query ends before now.
func (c *ClickHouse) LatestValues(ctx context.Context, q LatestQuery) ([]LatestValue, error) {
	if !q.Until.IsZero() {
		return c.latestBefore(ctx, q)
	}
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
	return c.readLatest(ctx, "SELECT m, dev, toUnixTimestamp64Micro(at) AS at_us, v FROM ("+strings.Join(parts, " UNION ALL ")+") ORDER BY m, dev", params)
}

// exactLatestWindow is how far before the end of a past window device readings are
// read minute by minute; before that the hourly summaries answer.
const exactLatestWindow = 48 * time.Hour

// latestBefore looks at the end of the window first, where most devices have their
// newest value, and reads the rest only for the devices that lack one.
func (c *ClickHouse) latestBefore(ctx context.Context, q LatestQuery) ([]LatestValue, error) {
	rolled, err := c.rolledFor(ctx, time.Hour)
	if err != nil {
		return nil, err
	}
	recent := q
	// A whole hour, so that no summary is cut in two.
	if from := q.Until.Add(-exactLatestWindow).Truncate(time.Hour); from.After(q.Since) {
		recent.Since = from
	}
	out, err := c.latestIn(ctx, recent, recent.Since, rolled)
	if err != nil || recent.Since.Equal(q.Since) {
		return out, err
	}
	type key struct {
		metric int
		device string
	}
	found, count := map[key]bool{}, map[string]int{}
	for _, v := range out {
		found[key{v.Metric, v.DeviceID}] = true
		count[v.DeviceID]++
	}
	older := q
	older.Until, older.DeviceIDs = recent.Since, nil
	for _, d := range q.DeviceIDs {
		if count[d] < len(q.Metrics) {
			older.DeviceIDs = append(older.DeviceIDs, d)
		}
	}
	if len(older.DeviceIDs) == 0 {
		return out, nil
	}
	rest, err := c.latestIn(ctx, older, older.Until, rolled)
	if err != nil {
		return nil, err
	}
	for _, v := range rest {
		if !found[key{v.Metric, v.DeviceID}] {
			out = append(out, v)
		}
	}
	slices.SortFunc(out, func(a, b LatestValue) int {
		return cmp.Or(cmp.Compare(a.Metric, b.Metric), cmp.Compare(a.DeviceID, b.DeviceID))
	})
	return out, nil
}

// latestIn reads the newest values in a window from the history. Device readings
// come from the minutes after exact and from the hourly summaries.
func (c *ClickHouse) latestIn(ctx context.Context, q LatestQuery, exact, rolled time.Time) ([]LatestValue, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "start": chTime(q.Since), "end": chTime(q.Until)}
	scope := "organization_id = {org:String} AND " + deviceFilter(params, q.DeviceIDs)
	const window = " AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}"
	from, to, hourly := hourlyRange(q.Since, q.Until, time.Hour, rolled)
	raw := window
	if hourly {
		if to.Before(exact) {
			exact = to // hours not summarized yet
		}
		params["h_from"], params["h_to"], params["exact"] = chTime(from), chTime(to), chTime(exact)
		raw += " AND (ts < {h_from:DateTime64(6, 'UTC')} OR ts >= {exact:DateTime64(6, 'UTC')})"
	}
	var parts []string
	for i, m := range q.Metrics {
		name := fmt.Sprintf("name%d", i)
		params[name] = chString(m.Name)
		if m.Source == MetricSourceApp {
			params[fmt.Sprintf("app%d", i)], params[fmt.Sprintf("stream%d", i)] = chString(m.ApplicationID), chString(m.Stream)
			parts = append(parts, fmt.Sprintf(`SELECT %[1]d AS m, device_id AS dev, ts AS t, value AS val FROM %[2]s.app_metrics
				WHERE %[3]s AND application_id = {app%[1]d:String} AND stream = {stream%[1]d:String} AND field = {name%[1]d:String}%[4]s`,
				i, c.database, scope, window))
			continue
		}
		where := fmt.Sprintf("%s AND name = {%s:String}", scope, name)
		parts = append(parts, fmt.Sprintf("SELECT %d AS m, device_id AS dev, ts AS t, value AS val FROM %s.device_metrics WHERE %s%s",
			i, c.database, where, raw))
		if hourly {
			// An hour carries its start as time, so any minute of the same hour is newer.
			parts = append(parts, fmt.Sprintf(`SELECT %d AS m, device_id AS dev, toDateTime64(hour, 6, 'UTC') AS t, sum_value / samples AS val
				FROM %s.device_metrics_1h FINAL
				WHERE %s AND hour >= {h_from:DateTime64(6, 'UTC')} AND hour < {h_to:DateTime64(6, 'UTC')}`, i, c.database, where))
		}
	}
	return c.readLatest(ctx, "SELECT m, dev, toUnixTimestamp64Micro(max(t)) AS at_us, argMax(val, t) AS v FROM ("+
		strings.Join(parts, " UNION ALL ")+") GROUP BY m, dev ORDER BY m, dev", params)
}

// WindowValues reads raw rows: the window is a day at most. FINAL, because a copy of a
// sample that has not merged yet would count twice in the number of readings and their sum.
func (c *ClickHouse) WindowValues(ctx context.Context, q LatestQuery) ([]WindowValue, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "since": chTime(q.Since)}
	scope := "organization_id = {org:String} AND " + deviceFilter(params, q.DeviceIDs) + " AND ts >= {since:DateTime64(6, 'UTC')}"
	var parts []string
	for i, m := range q.Metrics {
		params[fmt.Sprintf("name%d", i)] = chString(m.Name)
		table, where := "device_metrics", fmt.Sprintf("name = {name%d:String}", i)
		if m.Source == MetricSourceApp {
			params[fmt.Sprintf("app%d", i)], params[fmt.Sprintf("stream%d", i)] = chString(m.ApplicationID), chString(m.Stream)
			table, where = "app_metrics", fmt.Sprintf("application_id = {app%[1]d:String} AND stream = {stream%[1]d:String} AND field = {name%[1]d:String}", i)
		}
		parts = append(parts, fmt.Sprintf(`SELECT %d AS m, device_id AS dev, argMin(value, ts) AS first, argMax(value, ts) AS last,
				toUnixTimestamp64Micro(min(ts)) AS first_us, toUnixTimestamp64Micro(max(ts)) AS last_us,
				avg(value) AS av, min(value) AS lo, max(value) AS hi, toInt64(count()) AS n
			FROM %s.%s FINAL WHERE %s AND %s GROUP BY device_id`, i, c.database, table, scope, where))
	}
	out := []WindowValue{}
	err := c.query(ctx, "SELECT * FROM ("+strings.Join(parts, " UNION ALL ")+") ORDER BY m, dev", params, func(line []byte) error {
		var r struct {
			M       int     `json:"m"`
			Dev     string  `json:"dev"`
			First   float64 `json:"first"`
			Last    float64 `json:"last"`
			FirstUS int64   `json:"first_us"`
			LastUS  int64   `json:"last_us"`
			Avg     float64 `json:"av"`
			Min     float64 `json:"lo"`
			Max     float64 `json:"hi"`
			N       int64   `json:"n"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		out = append(out, WindowValue{Metric: r.M, DeviceID: r.Dev, First: r.First, Last: r.Last, Avg: r.Avg, Min: r.Min, Max: r.Max,
			Count: r.N, FirstAt: time.UnixMicro(r.FirstUS).UTC(), LastAt: time.UnixMicro(r.LastUS).UTC()})
		return nil
	})
	return out, err
}

func (c *ClickHouse) readLatest(ctx context.Context, sql string, params map[string]string) ([]LatestValue, error) {
	out := []LatestValue{}
	err := c.query(ctx, sql, params, func(line []byte) error {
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
