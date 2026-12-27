package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"strconv"
	"strings"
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
// stay separate, device charts keep scanning agent data only, and app data
// expires with the app data retention class (ClassApp).

func clickhouseAppMetricsDDL(table string) string {
	return `CREATE TABLE IF NOT EXISTS ` + table + ` (
	organization_id String,
	device_id       String,
	application_id  String,
	application     LowCardinality(String),
	stream          LowCardinality(String),
	field           String,
	ts              DateTime64(6, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
	event_hash      UInt64,
	value           Float64 CODEC(Gorilla, ZSTD(1))
) ENGINE = ReplacingMergeTree
PARTITION BY toMonday(ts)
ORDER BY (organization_id, device_id, application_id, stream, field, ts, event_hash)`
}

// appMetricsSelect turns events rows into app_metrics rows. %[1]s is the
// database, %[2]s an extra condition, %[3]d the field length cap, %[4]d the
// field count cap, %[5]d the keys looked at per object.
//
// The view runs inside every insert into events, so the work per event is
// bounded: each object is parsed once (JSONExtractKeysAndValuesRaw), only its
// first %[5]d keys are looked at, and only the small raw values are parsed again.
// event_hash keeps separate events with the same time apart; a copy of the same
// event folds into one row.
const appMetricsSelect = `SELECT organization_id, device_id, application_id, application, stream,
		kv.1 AS field, ts, cityHash64(event_id) AS event_hash, kv.2 AS value
	FROM %[1]s.events
	ARRAY JOIN arraySlice(arrayFilter(p -> length(p.1) <= %[3]d, arrayConcat(
		arrayMap(p -> (p.1, if(JSONType(p.2) = 'Bool', toFloat64(JSONExtractBool(p.2)), JSONExtractFloat(p.2))),
			arrayFilter(p -> match(p.1, '^[A-Za-z0-9_-]+$') AND JSONType(p.2) IN ('Int64', 'UInt64', 'Double', 'Bool'),
				arraySlice(JSONExtractKeysAndValuesRaw(data), 1, %[5]d))),
		arrayFlatten(arrayMap(p -> arrayMap(
				q -> (concat(p.1, '.', q.1), if(JSONType(q.2) = 'Bool', toFloat64(JSONExtractBool(q.2)), JSONExtractFloat(q.2))),
				arrayFilter(q -> match(q.1, '^[A-Za-z0-9_-]+$') AND JSONType(q.2) IN ('Int64', 'UInt64', 'Double', 'Bool'),
					arraySlice(JSONExtractKeysAndValuesRaw(p.2), 1, %[5]d))),
			arrayFilter(p -> match(p.1, '^[A-Za-z0-9_-]+$') AND JSONType(p.2) = 'Object',
				arraySlice(JSONExtractKeysAndValuesRaw(data), 1, %[5]d))))
	)), 1, %[4]d) AS kv
	WHERE device_id != '' AND application_id != '' AND stream != 'meteor' AND NOT startsWith(stream, 'meteor.') %[2]s`

// appMetricsKeysScanned is how many keys of each object the view looks at.
const appMetricsKeysScanned = 2 * AppMetricsMaxFields

const appMetricsColumns = "organization_id, device_id, application_id, application, stream, field, ts, event_hash, value"

func (c *ClickHouse) appMetricsSelect(extra string) string {
	return fmt.Sprintf(appMetricsSelect, c.database, extra, AppMetricsMaxFieldLen, AppMetricsMaxFields, appMetricsKeysScanned)
}

// Progress of copying the app events stored before version 3 (retention_progress).
const (
	appFillUntilJob = "app_metrics_fill_until" // copy everything before this: when the view started, plus a margin
	appFillJob      = "app_metrics_fill"       // copied up to here
	appFillChunk    = 24 * time.Hour
)

// migrateToV3 creates app_metrics and its view. It copies nothing, so startup
// stays fast on a large install: it records when the view started, and the
// retention job copies the older app events (fillAppMetrics). It can run again
// after a crash: the start only moves later, and rows copied twice fold into one.
func (c *ClickHouse) migrateToV3(ctx context.Context) error {
	db := c.database
	// A build from before version 3 made app_metrics without event_hash and
	// copied history itself. Its rows all come from events, so start over. Such
	// a build starting meanwhile (it does not take the schema lock) can create
	// its table again, so check the result and try again before recording v3.
	for attempt := 0; ; attempt++ {
		ok, err := c.appMetricsCurrent(ctx)
		if err != nil {
			return err
		}
		if ok {
			break
		}
		if attempt == 3 {
			return fmt.Errorf("app_metrics keeps its old layout: an older data plane is still running")
		}
		for _, sql := range []string{"DROP VIEW IF EXISTS " + db + ".app_metrics_mv", "DROP TABLE IF EXISTS " + db + ".app_metrics",
			"DROP TABLE IF EXISTS " + db + ".app_metrics_backfill",
			clickhouseAppMetricsDDL(db + ".app_metrics"),
			"CREATE MATERIALIZED VIEW IF NOT EXISTS " + db + ".app_metrics_mv TO " + db + ".app_metrics AS " + c.appMetricsSelect("")} {
			if err := c.exec(ctx, sql, nil, nil); err != nil {
				return err
			}
		}
	}
	// The margin covers device clocks ahead (ts up to MaxFutureSkew) and a writer
	// clock ahead of ClickHouse (received_at); rows copied twice fold into one.
	return c.exec(ctx, "INSERT INTO "+db+".retention_progress (job, done_until) VALUES ({job:String}, now64(6) + INTERVAL 10 MINUTE)",
		map[string]string{"job": appFillUntilJob}, nil)
}

// appMetricsCurrent reports whether app_metrics and its view both exist in the
// version 3 layout (with event_hash).
func (c *ClickHouse) appMetricsCurrent(ctx context.Context) (bool, error) {
	cols, err := c.columns(ctx, "app_metrics")
	if err != nil || !cols["event_hash"] {
		return false, err
	}
	n, err := c.queryInt(ctx, `SELECT toInt64(count()) AS n FROM system.tables
		WHERE database = {db:String} AND name = 'app_metrics_mv' AND position(create_table_query, 'event_hash') > 0`,
		map[string]string{"db": c.database})
	return n == 1, err
}

func (c *ClickHouse) progress(ctx context.Context, job string) (time.Time, error) {
	us, err := c.queryInt(ctx, "SELECT toInt64(toUnixTimestamp64Micro(max(done_until))) AS n FROM "+c.database+
		".retention_progress WHERE job = {job:String}", map[string]string{"job": job})
	if err != nil || us <= 0 {
		return time.Time{}, err
	}
	return time.UnixMicro(us).UTC(), nil
}

// fillAppMetrics copies app events stored before the view started into
// app_metrics, a day at a time from the oldest, saving progress after each day
// so an interrupted run resumes. Charts miss those older points until it ends.
func (c *ClickHouse) fillAppMetrics(ctx context.Context) error {
	db := c.database
	until, err := c.progress(ctx, appFillUntilJob)
	if err != nil || until.IsZero() {
		return err
	}
	done, err := c.progress(ctx, appFillJob)
	if err != nil || !done.Before(until) {
		return err
	}
	from := done
	if from.IsZero() {
		// Counted apart from min(ts): an event dated 1970 is not "no events".
		n, err := c.queryInt(ctx, "SELECT toInt64(count()) AS n FROM "+db+".events WHERE retention_class = {class:String}",
			map[string]string{"class": string(ClassApp)})
		if err != nil {
			return err
		}
		from = until
		if n > 0 {
			us, err := c.queryInt(ctx, "SELECT toInt64(toUnixTimestamp64Micro(min(ts))) AS n FROM "+db+".events WHERE retention_class = {class:String}",
				map[string]string{"class": string(ClassApp)})
			if err != nil {
				return err
			}
			if oldest := time.UnixMicro(us).UTC().Truncate(time.Hour); oldest.Before(until) {
				from = oldest
			}
		}
	}
	// The last chunk has no ts upper bound: an event received before the cutoff
	// can carry a later ts (device clock ahead by up to the future skew allowed).
	insert := func(last bool) string {
		cond := "AND retention_class = '" + string(ClassApp) + "' AND ts >= {start:DateTime64(6, 'UTC')}" +
			" AND received_at < {until:DateTime64(6, 'UTC')}" // later events went through the view
		if !last {
			cond += " AND ts < {end:DateTime64(6, 'UTC')}"
		}
		return "INSERT INTO " + db + ".app_metrics (" + appMetricsColumns + ") " + c.appMetricsSelect(cond)
	}
	for start := from; ; start = start.Add(appFillChunk) {
		end := start.Add(appFillChunk)
		if !end.Before(until) {
			end = until
		}
		last := !end.Before(until)
		if start.Before(end) || last {
			if err := c.exec(ctx, insert(last), map[string]string{"start": chTime(start), "end": chTime(end), "until": chTime(until)}, bulkInsert); err != nil {
				return fmt.Errorf("copy app events from %s: %w", start.Format(time.RFC3339), err)
			}
		}
		if err := c.exec(ctx, "INSERT INTO "+db+".retention_progress (job, done_until) VALUES ({job:String}, {end:DateTime64(6, 'UTC')})",
			map[string]string{"job": appFillJob, "end": chTime(end)}, nil); err != nil {
			return err
		}
		if !end.Before(until) {
			return nil
		}
	}
}

// AppStreams lists the streams and fields applications on the device sent
// since q.Since, most recently seen first, with the caps of AppStreamsMax and
// AppStreamFieldsMax; MoreStreams and MoreFields count exactly what was left out.
func (c *ClickHouse) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	params := map[string]string{"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "since": chTime(q.Since)}
	sql := fmt.Sprintf(`SELECT application_id, any(application) AS application, stream,
			toUnixTimestamp64Micro(max(last)) AS last_us, count() AS n,
			arraySlice(arraySort(x -> (-x.1, x.2), groupArray((toUnixTimestamp64Micro(last), field, newest))), 1, %d) AS top,
			top.1 AS ats, top.2 AS fields, top.3 AS vals,
			count() OVER () AS total
		FROM (
			SELECT application_id, any(application) AS application, stream, field, max(ts) AS last, argMax(value, ts) AS newest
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
			ApplicationID string    `json:"application_id"`
			Application   string    `json:"application"`
			Stream        string    `json:"stream"`
			LastUS        int64     `json:"last_us"`
			N             int       `json:"n"`
			Fields        []string  `json:"fields"`
			Ats           []int64   `json:"ats"`
			Vals          []float64 `json:"vals"`
			Total         int       `json:"total"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		latest := make([]FieldValue, len(r.Fields))
		for i := range latest {
			latest[i] = FieldValue{Value: r.Vals[i], At: time.UnixMicro(r.Ats[i]).UTC()}
		}
		res.Streams = append(res.Streams, AppStream{ApplicationID: r.ApplicationID, Application: r.Application,
			Stream: r.Stream, Fields: r.Fields, Latest: latest, MoreFields: r.N - len(r.Fields), LastSeen: time.UnixMicro(r.LastUS).UTC()})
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
	// One sample per event and time: unmerged copies of an event must not skew avg and count.
	sql := fmt.Sprintf(`SELECT field AS name, intDiv(toUnixTimestamp64Micro(ts), %d) * %d AS bucket,
			avg(value) AS avg, min(value) AS min, max(value) AS max, count() AS n
		FROM (
			SELECT field, ts, any(value) AS value FROM %s.app_metrics
			WHERE organization_id = {org:String} AND device_id = {dev:String} AND application_id = {app:String}
				AND stream = {stream:String} AND field IN {fields:Array(String)}
				AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}
			GROUP BY field, ts, event_hash
		)
		GROUP BY name, bucket ORDER BY name, bucket`, width, width, c.database)
	return c.readSeries(ctx, sql, params)
}

// AppMetricsCSV writes one row per event with the requested fields as columns.
// Field names match appMetricsFieldName (A-Z a-z 0-9 _ - and one '.'), so they
// are safe as quoted column names; their values still go in as query parameters.
// Only events with at least one of the fields are rows (an all-empty row says
// nothing). The LIMIT keeps events that arrive after checkDownloadSize from
// pushing the file past the cap.
// The inner query uses its own aliases (c0, c1, ...) so a field called "value"
// or "ts" cannot shadow a column of app_metrics.
func (c *ClickHouse) AppMetricsCSV(ctx context.Context, q AppMetricsQuery, fn func(io.Reader) error) error {
	params := map[string]string{
		"org": chString(q.OrganizationID), "dev": chString(q.DeviceID), "app": chString(q.ApplicationID),
		"stream": chString(q.Stream), "fields": chArray(q.Fields), "start": chTime(q.Start), "end": chTime(q.End),
	}
	where := `FROM ` + c.database + `.app_metrics
		WHERE organization_id = {org:String} AND device_id = {dev:String} AND application_id = {app:String}
			AND stream = {stream:String} AND field IN {fields:Array(String)}
			AND ts >= {start:DateTime64(6, 'UTC')} AND ts < {end:DateTime64(6, 'UTC')}`

	if err := c.checkDownloadSize(ctx, where, params); err != nil {
		return err
	}

	inner := make([]string, 0, len(q.Fields))
	outer := make([]string, 0, len(q.Fields))
	for i, name := range appMetricsCSVColumns(q.Fields) {
		if !appMetricsFieldName.MatchString(q.Fields[i]) {
			return fmt.Errorf("invalid field %q", q.Fields[i])
		}
		p := fmt.Sprintf("f%d", i)
		params[p] = chString(q.Fields[i])
		inner = append(inner, fmt.Sprintf("anyIfOrNull(value, field = {%s:String}) AS c%d", p, i))
		outer = append(outer, fmt.Sprintf("c%d AS `%s`", i, name))
	}
	sql := `SELECT t AS time, ` + strings.Join(outer, ", ") + ` FROM (
		SELECT ts AS t, event_hash AS h, ` + strings.Join(inner, ", ") + ` ` + where + `
		GROUP BY ts, event_hash
	) ORDER BY t, h LIMIT ` + strconv.Itoa(AppMetricsDownloadMaxRows) + ` FORMAT CSVWithNames`
	settings := map[string]string{
		"readonly":                           "2",
		"format_csv_null_representation":     "",
		"output_format_csv_crlf_end_of_line": "0",
		"max_execution_time":                 strconv.FormatFloat(max(c.queryTimeout, appMetricsDownloadQueryTime).Seconds(), 'f', 3, 64),
	}
	resp, err := c.do(ctx, sql, params, settings, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return fn(resp.Body)
}

// appMetricsDownloadQueryTime is the least time the CSV query may run: it
// writes up to AppMetricsDownloadMaxRows rows, more than a chart ever reads.
const appMetricsDownloadQueryTime = time.Minute

// checkDownloadSize returns ErrTooManyRows when the window holds more than
// AppMetricsDownloadMaxRows events. Values are counted first (cheap, and never
// fewer than events); events are only counted, up to the cap, when that is over.
func (c *ClickHouse) checkDownloadSize(ctx context.Context, where string, params map[string]string) error {
	if c.queryTimeout > 0 {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, c.queryTimeout)
		defer cancel()
	}
	values, err := c.queryInt(ctx, `SELECT count() AS n `+where, params)
	if err != nil || values <= AppMetricsDownloadMaxRows {
		return err
	}
	events, err := c.queryInt(ctx, fmt.Sprintf(`SELECT count() AS n FROM (SELECT 1 %s GROUP BY ts, event_hash LIMIT %d)`,
		where, AppMetricsDownloadMaxRows+1), params)
	if err != nil {
		return err
	}
	if events > AppMetricsDownloadMaxRows {
		return ErrTooManyRows
	}
	return nil
}

var appMetricsFieldName = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}(\.[A-Za-z0-9_-]{1,64})?$`)
