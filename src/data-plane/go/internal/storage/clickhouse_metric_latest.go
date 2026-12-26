package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"time"
)

// The newest value of every metric on every device, in ClickHouse.
//
// device_metrics and app_metrics are sorted by device first, so "which metrics
// exist in this organization" would scan all of them. metric_latest holds one
// row per metric and device (after merges), filled by a view on each table. It
// answers the catalog and the latest values. Rows may still be split between
// parts, so every read groups them.
//
// A view sees every insert, copies included. Only the newest time and its value
// are kept, so a copy changes nothing.

func clickhouseMetricLatestDDL(db string) string {
	return `CREATE TABLE IF NOT EXISTS ` + db + `.metric_latest (
	organization_id String,
	source          LowCardinality(String),
	application_id  String,
	stream          LowCardinality(String),
	name            String,
	device_id       String,
	application     SimpleAggregateFunction(anyLast, String),
	last_at         SimpleAggregateFunction(max, DateTime64(6, 'UTC')),
	last_value      AggregateFunction(argMax, Float64, DateTime64(6, 'UTC'))
) ENGINE = AggregatingMergeTree
ORDER BY (organization_id, source, application_id, stream, name, device_id)`
}

const metricLatestColumns = "organization_id, source, application_id, stream, name, device_id, application, last_at, last_value"

// metricLatestSelect summarizes rows of device_metrics or app_metrics. The
// source columns are read through an inner query, because an alias such as
// "stream" or "name" would otherwise replace the column in GROUP BY and WHERE.
func (c *ClickHouse) metricLatestSelect(source, where string) string {
	cols := "'' AS app_id, '' AS app, '' AS str, name AS metric"
	table := "device_metrics"
	cond := "name != '" + SnapshotMetric + "'"
	if source == MetricSourceApp {
		cols = "application_id AS app_id, toString(application) AS app, toString(stream) AS str, field AS metric"
		table, cond = "app_metrics", "1"
	}
	return `SELECT org AS organization_id, '` + source + `' AS source, app_id AS application_id, str AS stream,
		toString(metric) AS name, dev AS device_id, anyLast(app) AS application, max(t) AS last_at, argMaxState(v, t) AS last_value
	FROM (SELECT organization_id AS org, device_id AS dev, ` + cols + `, ts AS t, value AS v
		FROM ` + c.database + `.` + table + ` WHERE ` + cond + where + `)
	GROUP BY org, app_id, str, metric, dev`
}

var metricSources = []string{MetricSourceDevice, MetricSourceApp}

// migrateToV5 creates metric_latest and its views. It copies nothing, so startup
// stays fast: devices that still report appear with their next message, and the
// retention job adds the others (fillMetricLatest).
func (c *ClickHouse) migrateToV5(ctx context.Context) error {
	if err := c.exec(ctx, clickhouseMetricLatestDDL(c.database), nil, nil); err != nil {
		return err
	}
	for _, source := range metricSources {
		view := "CREATE MATERIALIZED VIEW IF NOT EXISTS " + c.database + ".metric_latest_" + source + "_mv TO " +
			c.database + ".metric_latest AS " + c.metricLatestSelect(source, "")
		if err := c.exec(ctx, view, nil, nil); err != nil {
			return err
		}
	}
	return nil
}

const (
	// Not the "metric_latest_fill" of a first version, which went back five weeks only:
	// where that is done, the longer one still runs.
	metricLatestFillJob = "metric_latest_fill_13w"
	// Weekly steps, like the partitions, back past the 90 days that app data is kept
	// by default. A step groups to one row per metric and device.
	metricLatestFillStep  = 7 * 24 * time.Hour
	metricLatestFillSteps = 13
)

// fillMetricLatest adds the metrics stored before the views existed, once, a week
// at a time. It starts over after an interrupted run, which changes nothing.
func (c *ClickHouse) fillMetricLatest(ctx context.Context, now time.Time) error {
	done, err := c.progress(ctx, metricLatestFillJob)
	if err != nil || !done.IsZero() {
		return err
	}
	for step := range metricLatestFillSteps {
		end := now.Add(-time.Duration(step) * metricLatestFillStep)
		p := map[string]string{"start": chTime(end.Add(-metricLatestFillStep)), "end": chTime(end)}
		where := " AND ts >= {start:DateTime64(6, 'UTC')}"
		if step > 0 { // The newest step has no end: a device's clock may run ahead.
			where += " AND ts < {end:DateTime64(6, 'UTC')}"
		}
		for _, source := range metricSources {
			if err := c.exec(ctx, "INSERT INTO "+c.database+".metric_latest ("+metricLatestColumns+") "+
				c.metricLatestSelect(source, where), p, nil); err != nil {
				return fmt.Errorf("%s metrics before %s: %w", source, end.Format(time.RFC3339), err)
			}
		}
	}
	return c.exec(ctx, "INSERT INTO "+c.database+".retention_progress (job, done_until) VALUES ({job:String}, {end:DateTime64(6, 'UTC')})",
		map[string]string{"job": metricLatestFillJob, "end": chTime(now)}, nil)
}

// expireMetricLatest removes metrics whose newest value is past the period of
// the data it came from.
func (c *ClickHouse) expireMetricLatest(ctx context.Context, r Retention, now time.Time) error {
	for source, class := range map[string]RetentionClass{MetricSourceDevice: ClassMetrics, MetricSourceApp: ClassApp} {
		before, expires := r.cutoff(class, now)
		if !expires {
			continue
		}
		where := " WHERE source = {source:String} AND last_at < {before:DateTime64(6, 'UTC')}"
		p := map[string]string{"source": source, "before": chTime(before)}
		n, err := c.queryInt(ctx, "SELECT toInt64(count()) AS n FROM "+c.database+".metric_latest"+where, p)
		if err != nil {
			return err
		}
		if n == 0 {
			continue
		}
		if err := c.exec(ctx, "DELETE FROM "+c.database+".metric_latest"+where, p, nil); err != nil {
			return err
		}
	}
	return nil
}

// deviceFilterChunk keeps one parameter under ClickHouse's limit for a request
// field (http_max_field_value_size, 128 KiB).
const deviceFilterChunk = 2000

// deviceFilter adds the devices to params and returns the condition that selects them.
func deviceFilter(params map[string]string, ids []string) string {
	var conds []string
	for chunk := range slices.Chunk(ids, deviceFilterChunk) {
		p := fmt.Sprintf("devs%d", len(conds))
		params[p] = chArray(chunk)
		conds = append(conds, "device_id IN {"+p+":Array(String)}")
	}
	return "(" + strings.Join(conds, " OR ") + ")"
}

// MetricCatalog lists the metrics reported since q.Since, those on most devices first.
func (c *ClickHouse) MetricCatalog(ctx context.Context, q MetricCatalogQuery) (MetricCatalogResult, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "since": chTime(q.Since)}
	where := "organization_id = {org:String}"
	if q.DeviceIDs != nil {
		where += " AND " + deviceFilter(params, q.DeviceIDs)
	}
	if q.Source != "" {
		where += " AND source = {source:String}"
		params["source"] = chString(q.Source)
	}
	if q.ApplicationID != "" {
		where += " AND application_id = {app:String}"
		params["app"] = chString(q.ApplicationID)
	}
	having := ""
	for i, term := range q.Search {
		p := fmt.Sprintf("term%d", i)
		having += " AND positionCaseInsensitiveUTF8(concat(name, ' ', stream, ' ', app), {" + p + ":String}) > 0"
		params[p] = chString(term)
	}
	sql := fmt.Sprintf(`SELECT source, application_id, anyLast(app) AS application, stream, name, toInt64(count()) AS devices,
			toUnixTimestamp64Micro(max(last)) AS last_us, toInt64(count() OVER ()) AS total
		FROM (
			SELECT source, application_id, stream, name, device_id, anyLast(application) AS app, max(last_at) AS last
			FROM %s.metric_latest WHERE %s
			GROUP BY source, application_id, stream, name, device_id
			HAVING last >= {since:DateTime64(6, 'UTC')}%s
		)
		GROUP BY source, application_id, stream, name
		ORDER BY devices DESC, name, stream, application_id
		LIMIT %d`, c.database, where, having, MetricCatalogMax)
	res := MetricCatalogResult{Metrics: []CatalogMetric{}}
	total := 0
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			MetricRef
			Application string `json:"application"`
			Devices     int64  `json:"devices"`
			LastUS      int64  `json:"last_us"`
			Total       int    `json:"total"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		total = r.Total
		res.Metrics = append(res.Metrics, CatalogMetric{MetricRef: r.MetricRef, Application: r.Application,
			Devices: r.Devices, LastSeen: time.UnixMicro(r.LastUS).UTC()})
		return nil
	})
	if err != nil {
		return MetricCatalogResult{}, err
	}
	res.More = max(0, total-len(res.Metrics))
	return res, nil
}

// SearchTerms splits what a person typed into the terms MetricCatalogQuery
// matches: "motor temp" and "motor_temp" both find motor_temp_c.
func SearchTerms(s string) []string {
	return strings.FieldsFunc(s, func(r rune) bool { return r == ' ' || r == '_' || r == '\t' })
}
