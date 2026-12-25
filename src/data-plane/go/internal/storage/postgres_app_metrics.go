package storage

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"math"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
)

// App metrics in PostgreSQL.
//
// PostgreSQL has no app_metrics table: discovery, charts and downloads read the
// numeric fields straight from the app events in dataplane.events, with the same
// rules as the ClickHouse view: top-level keys and keys one level down
// ("phases.l1"), booleans as 1 and 0, keys of A-Z a-z 0-9 _ - only, at most
// AppMetricsMaxFields fields of at most AppMetricsMaxFieldLen characters per
// event (top-level keys first, each in PostgreSQL's key order: shortest first), platform streams
// ("meteor", "meteor.*") and events without a device left out. Fine for the
// small installations that run without ClickHouse.

// pgAppEvents selects one device's app events; $1 is the organization, $2 the device.
const pgAppEvents = `organization_id = $1 AND device_id = $2 AND device_id <> '' AND application_id <> ''
	AND stream <> 'meteor' AND stream NOT LIKE 'meteor.%'`

// pgNumber turns the jsonb value j into float8: numbers that fit, true as 1,
// false as 0, NULL for anything else.
func pgNumber(j string) string {
	return `CASE jsonb_typeof(` + j + `)
		WHEN 'number' THEN CASE WHEN (` + j + `)::numeric = 0 OR abs((` + j + `)::numeric) BETWEEN 1e-307 AND 1e308
			THEN (` + j + `)::numeric::float8 END
		WHEN 'boolean' THEN CASE WHEN (` + j + `)::boolean THEN 1::float8 ELSE 0::float8 END END`
}

// pgAppFields is a lateral subquery of the numeric fields (field, value) of e.data.
var pgAppFields = fmt.Sprintf(`(
	SELECT field, value FROM (
		SELECT k1.key AS field, %[1]s AS value, k1.n * 1000 AS n
		FROM jsonb_each(CASE WHEN jsonb_typeof(e.data) = 'object' THEN e.data ELSE '{}'::jsonb END) WITH ORDINALITY k1(key, value, n)
		WHERE k1.n <= %[3]d AND k1.key ~ '^[A-Za-z0-9_-]+$' AND jsonb_typeof(k1.value) IN ('number', 'boolean')
		UNION ALL
		SELECT k1.key || '.' || k2.key, %[2]s, 1000000 + k1.n * 1000 + k2.n
		FROM jsonb_each(CASE WHEN jsonb_typeof(e.data) = 'object' THEN e.data ELSE '{}'::jsonb END) WITH ORDINALITY k1(key, value, n)
		CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(k1.value) = 'object' THEN k1.value ELSE '{}'::jsonb END) WITH ORDINALITY k2(key, value, n)
		WHERE k1.n <= %[3]d AND k1.key ~ '^[A-Za-z0-9_-]+$' AND jsonb_typeof(k1.value) = 'object'
			AND k2.n <= %[3]d AND k2.key ~ '^[A-Za-z0-9_-]+$' AND jsonb_typeof(k2.value) IN ('number', 'boolean')
	) x WHERE length(field) <= %[4]d AND value IS NOT NULL ORDER BY n LIMIT %[5]d
)`, pgNumber("k1.value"), pgNumber("k2.value"), appMetricsKeysScanned, AppMetricsMaxFieldLen, AppMetricsMaxFields)

// pgFieldValue is the float8 value in e.data of the field path a or a.b; b is
// ” for a top-level key. -> on a number, string or array gives NULL, so only
// objects are looked into.
func pgFieldValue(a, b string) string {
	return pgNumber(`CASE WHEN ` + b + ` = '' THEN e.data -> ` + a + ` ELSE e.data -> ` + a + ` -> ` + b + ` END`)
}

// pgAppStreamsSample is how many of each stream's most recent events with
// numbers, booleans or objects discovery reads fields from: a field only older
// events carried is not listed.
const pgAppStreamsSample = 100

// AppStreams lists the streams and fields applications on the device sent
// since q.Since, most recently seen first, with the caps of AppStreamsMax and
// AppStreamFieldsMax; MoreStreams and MoreFields count what was left out.
// Fields come from each stream's pgAppStreamsSample most recent events, so a
// week of data stays cheap to scan.
func (p *Postgres) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	sql := fmt.Sprintf(`
		WITH s AS (
			SELECT application_id, max(application) AS application, stream
			FROM dataplane.events WHERE %[2]s AND ts >= $3
			GROUP BY application_id, stream
		), f AS (
			SELECT s.application_id, s.stream, f.field, max(e.ts) AS last
			FROM s CROSS JOIN LATERAL (
				SELECT ts, data FROM dataplane.events
				WHERE organization_id = $1 AND stream = s.stream AND device_id = $2 AND application_id = s.application_id AND ts >= $3
					AND jsonb_typeof(data) = 'object' AND EXISTS (SELECT 1 FROM jsonb_each(data) v
						WHERE jsonb_typeof(v.value) IN ('number', 'boolean', 'object'))
				ORDER BY ts DESC LIMIT %[5]d
			) e CROSS JOIN LATERAL %[1]s f
			GROUP BY s.application_id, s.stream, f.field
		)
		SELECT s.application_id, s.application, s.stream, max(f.last) AS last, count(*),
			(array_agg(f.field ORDER BY f.last DESC, f.field))[1:%[3]d], count(*) OVER ()
		FROM s JOIN f ON f.application_id = s.application_id AND f.stream = s.stream
		GROUP BY s.application_id, s.application, s.stream
		ORDER BY last DESC, s.stream, s.application_id LIMIT %[4]d`,
		pgAppFields, pgAppEvents, AppStreamFieldsMax, AppStreamsMax, pgAppStreamsSample)
	res := AppStreamsResult{Streams: []AppStream{}}
	err := p.bounded(ctx, func(tx pgx.Tx) error {
		rows, err := tx.Query(ctx, sql, q.OrganizationID, q.DeviceID, q.Since)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var s AppStream
			var n, total int
			if err := rows.Scan(&s.ApplicationID, &s.Application, &s.Stream, &s.LastSeen, &n, &s.Fields, &total); err != nil {
				return err
			}
			s.LastSeen, s.MoreFields = s.LastSeen.UTC(), n-len(s.Fields)
			res.Streams = append(res.Streams, s)
			res.MoreStreams = total - AppStreamsMax
		}
		return rows.Err()
	})
	if err != nil {
		return AppStreamsResult{}, err
	}
	if res.MoreStreams < 0 {
		res.MoreStreams = 0
	}
	return res, nil
}

// pgAppStreamEvents selects one application stream's events in [start, end):
// $1 organization, $2 device, $3 application, $4 stream, $5 start, $6 end.
const pgAppStreamEvents = pgAppEvents + ` AND application_id = $3 AND stream = $4 AND ts >= $5 AND ts < $6`

// AppMetrics reads the requested fields of one application stream in one query.
func (p *Postgres) AppMetrics(ctx context.Context, q AppMetricsQuery) ([]MetricSeries, error) {
	if q.Bucket < time.Second {
		return nil, fmt.Errorf("bucket is too small")
	}
	sql := `SELECT name, bucket, avg(v), min(v), max(v), count(*) FROM (
			SELECT f.name, date_bin($7::interval, e.ts, TIMESTAMPTZ 'epoch') AS bucket, ` + pgFieldValue("f.a", "f.b") + ` AS v
			FROM dataplane.events e CROSS JOIN (
				SELECT name, split_part(name, '.', 1) AS a, split_part(name, '.', 2) AS b FROM unnest($8::text[]) AS name
				WHERE name ~ '^[A-Za-z0-9_-]{1,64}(\.[A-Za-z0-9_-]{1,64})?$'
			) f
			WHERE ` + pgAppStreamEvents + `
		) s WHERE v IS NOT NULL GROUP BY name, bucket ORDER BY name, bucket`
	index := map[string]int{}
	var out []MetricSeries
	err := p.bounded(ctx, func(tx pgx.Tx) error {
		rows, err := tx.Query(ctx, sql, q.OrganizationID, q.DeviceID, q.ApplicationID, q.Stream, q.Start, q.End,
			fmt.Sprintf("%d microseconds", q.Bucket.Microseconds()), q.Fields)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var name string
			var pt MetricPoint
			if err := rows.Scan(&name, &pt.Start, &pt.Avg, &pt.Min, &pt.Max, &pt.Count); err != nil {
				return err
			}
			pt.Start = pt.Start.UTC()
			i, ok := index[name]
			if !ok {
				i = len(out)
				index[name] = i
				out = append(out, MetricSeries{Name: name})
			}
			out[i].Points = append(out[i].Points, pt)
		}
		return rows.Err()
	})
	return out, err
}

// AppMetricsCSV writes one row per event that has at least one of the fields,
// in the layout of the ClickHouse download: a quoted header row, the time as
// "2006-01-02 15:04:05.000000" UTC, numbers unquoted, empty where the event
// lacks the field.
func (p *Postgres) AppMetricsCSV(ctx context.Context, q AppMetricsQuery, fn func(io.Reader) error) error {
	if len(q.Fields) == 0 {
		return fmt.Errorf("no fields")
	}
	values := make([]string, len(q.Fields))
	for i, f := range q.Fields {
		if !appMetricsFieldName.MatchString(f) {
			return fmt.Errorf("invalid field %q", f)
		}
		values[i] = pgFieldValue(fmt.Sprintf("$%d::text", 7+2*i), fmt.Sprintf("$%d::text", 8+2*i))
	}
	args := []any{q.OrganizationID, q.DeviceID, q.ApplicationID, q.Stream, q.Start, q.End}
	for _, f := range q.Fields {
		a, b, _ := strings.Cut(f, ".")
		args = append(args, a, b)
	}
	cols := make([]string, len(q.Fields))
	for i := range q.Fields {
		cols[i] = fmt.Sprintf("c%d", i)
		values[i] += " AS " + cols[i]
	}
	filtered := `SELECT ts, event_id, ` + strings.Join(cols, ", ") + ` FROM (
			SELECT e.ts, e.event_id, ` + strings.Join(values, ", ") + ` FROM dataplane.events e WHERE ` + pgAppStreamEvents + `
		) r WHERE coalesce(` + strings.Join(cols, ", ") + `) IS NOT NULL`

	// The rows stream while the client reads them; the request's context ends
	// a download the API gives up on sooner.
	timeout := max(p.queryTimeout, pgAppMetricsDownloadTime)
	tx, err := p.pool.BeginTx(ctx, pgx.TxOptions{AccessMode: pgx.ReadOnly})
	if err != nil {
		return err
	}
	defer tx.Rollback(context.Background())
	if _, err := tx.Exec(ctx, fmt.Sprintf("SET LOCAL statement_timeout = %d", timeout.Milliseconds())); err != nil {
		return err
	}
	var n int
	if err := tx.QueryRow(ctx, `SELECT count(*) FROM (`+filtered+` LIMIT `+strconv.Itoa(AppMetricsDownloadMaxRows+1)+`) c`,
		args...).Scan(&n); err != nil {
		return err
	}
	if n > AppMetricsDownloadMaxRows {
		return ErrTooManyRows
	}
	rows, err := tx.Query(ctx, filtered+` ORDER BY ts, event_id LIMIT `+strconv.Itoa(AppMetricsDownloadMaxRows), args...)
	if err != nil {
		return err
	}
	defer rows.Close()
	var head bytes.Buffer
	head.WriteString(`"time"`)
	for _, name := range appMetricsCSVColumns(q.Fields) {
		head.WriteString(`,"` + name + `"`)
	}
	head.WriteByte('\n')
	return fn(&pgCSVReader{rows: rows, buf: head, fields: len(q.Fields)})
}

// pgCSVReader turns rows of (ts, event_id, values...) into CSV lines as they are read.
type pgCSVReader struct {
	rows   pgx.Rows
	buf    bytes.Buffer
	fields int
	done   bool
}

func (r *pgCSVReader) Read(b []byte) (int, error) {
	for r.buf.Len() < len(b) && !r.done {
		if !r.rows.Next() {
			r.done = true
			if err := r.rows.Err(); err != nil {
				return 0, err
			}
			break
		}
		var ts time.Time
		var id string
		vals := make([]*float64, r.fields)
		dest := []any{&ts, &id}
		for i := range vals {
			dest = append(dest, &vals[i])
		}
		if err := r.rows.Scan(dest...); err != nil {
			return 0, err
		}
		r.buf.WriteString(`"` + ts.UTC().Format("2006-01-02 15:04:05.000000") + `"`)
		for _, v := range vals {
			r.buf.WriteByte(',')
			if v != nil {
				r.buf.WriteString(csvNumber(*v))
			}
		}
		r.buf.WriteByte('\n')
	}
	if r.buf.Len() == 0 && r.done {
		return 0, io.EOF
	}
	return r.buf.Read(b)
}

// pgAppMetricsDownloadTime bounds the CSV statement, which stays open while the file is sent.
const pgAppMetricsDownloadTime = 5 * time.Minute

// csvNumber writes v in its shortest form, with an exponent only for very large
// or very small values (as ClickHouse does).
func csvNumber(v float64) string {
	if a := math.Abs(v); a != 0 && (a < 1e-6 || a >= 1e21) {
		return strconv.FormatFloat(v, 'e', -1, 64)
	}
	return strconv.FormatFloat(v, 'f', -1, 64)
}
