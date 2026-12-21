package storage

import (
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Data exports (cmd/export-worker, docs/data-plane/exports.md) read application
// events of one organization, received in one time window, and let ClickHouse
// encode them as Parquet. Only what applications send is exported: the app
// retention class without the platform's own meteor.* streams.

// ExportWindow selects the rows of one export window.
type ExportWindow struct {
	OrganizationID string
	ApplicationIDs []string // empty: every application
	Start, End     time.Time
}

// ExportGroup is one application stream with rows in a window.
type ExportGroup struct {
	ApplicationID string
	Application   string
	Stream        string
	Rows          int64
}

// ExportColumns are the fixed Parquet columns, in order (contract: docs/data-plane/exports.md).
// "data" (the payload as JSON) is left out when an export says so; typed columns follow.
var ExportColumns = []string{
	"event_id", "organization_id", "application_id", "application", "device_id", "environment",
	"stream", "type", "ts", "received_at", "seq", "schema_version", "data",
}

// ExportField is a payload field written as its own column data_<Name>. Path is
// keys separated by dots (validated by the control plane; passed as query
// parameters, never spliced into SQL). Hash writes hex(SHA-256(salt || value)).
type ExportField struct {
	Name string `json:"name"`
	Path string `json:"path"`
	Type string `json:"type"` // string | int64 | float64 | bool | timestamp
	Hash bool   `json:"hash"`
}

// ExportShape is which columns one export writes, and in which file format.
type ExportShape struct {
	Fields   []ExportField
	OmitData bool
	HashSalt string
	Format   string // ExportParquet (default) | ExportCSV
}

// File formats of export data files.
const (
	ExportParquet = "parquet"
	ExportCSV     = "csv" // gzipped, header row, ClickHouse CSVWithNames
)

var (
	exportFieldName = regexp.MustCompile(`^[a-z][a-z0-9_]{0,62}$`)
	exportFieldKey  = regexp.MustCompile(`^[A-Za-z0-9_\-]{1,64}$`)
	exportFieldType = map[string]string{
		"string": "Nullable(String)", "int64": "Nullable(Int64)", "float64": "Nullable(Float64)", "bool": "Nullable(Bool)",
	}
)

// Columns lists the Parquet columns the shape writes, in order.
func (s ExportShape) Columns() []string {
	out := make([]string, 0, len(ExportColumns)+len(s.Fields))
	for _, c := range ExportColumns {
		if c == "data" && s.OmitData {
			continue
		}
		out = append(out, c)
	}
	for _, f := range s.Fields {
		out = append(out, "data_"+f.Name)
	}
	return out
}

// selectList builds the extra select expressions and their parameters.
func (s ExportShape) selectList(params map[string]string) (string, error) {
	var b strings.Builder
	if !s.OmitData {
		b.WriteString(", data")
	}
	for i, f := range s.Fields {
		if !exportFieldName.MatchString(f.Name) {
			return "", fmt.Errorf("export column name %q", f.Name)
		}
		keys := strings.Split(f.Path, ".")
		args := make([]string, len(keys))
		for j, k := range keys {
			if !exportFieldKey.MatchString(k) {
				return "", fmt.Errorf("export column %s: path %q", f.Name, f.Path)
			}
			p := fmt.Sprintf("f%d_%d", i, j)
			params[p] = chString(k)
			args[j] = "{" + p + ":String}"
		}
		path := strings.Join(args, ", ")
		var expr string
		switch {
		case f.Type == "timestamp":
			expr = fmt.Sprintf("parseDateTime64BestEffortOrNull(JSONExtract(data, %s, 'Nullable(String)'), 6, 'UTC')", path)
		case exportFieldType[f.Type] != "":
			expr = fmt.Sprintf("JSONExtract(data, %s, '%s')", path, exportFieldType[f.Type])
		default:
			return "", fmt.Errorf("export column %s: type %q", f.Name, f.Type)
		}
		if f.Hash {
			params["salt"] = chString(s.HashSalt)
			expr = fmt.Sprintf("if(isNull(%[1]s), NULL, lower(hex(SHA256(concat({salt:String}, toString(%[1]s))))))", expr)
		}
		fmt.Fprintf(&b, ", %s AS data_%s", expr, f.Name)
	}
	return b.String(), nil
}

func exportWhere(w ExportWindow) (string, map[string]string) {
	params := map[string]string{"org": chString(w.OrganizationID), "start": chTime(w.Start), "end": chTime(w.End)}
	where := `organization_id = {org:String} AND retention_class = 'app' AND application_id != ''
		AND NOT startsWith(stream, 'meteor.')
		AND received_at >= {start:DateTime64(6, 'UTC')} AND received_at < {end:DateTime64(6, 'UTC')}`
	if len(w.ApplicationIDs) > 0 {
		params["apps"] = chArray(w.ApplicationIDs)
		where += ` AND application_id IN {apps:Array(String)}`
	}
	return where, params
}

// ExportGroups lists the application streams with rows in the window, with
// distinct event counts, ordered by application and stream.
func (c *ClickHouse) ExportGroups(ctx context.Context, w ExportWindow) ([]ExportGroup, error) {
	where, params := exportWhere(w)
	sql := fmt.Sprintf(`SELECT application_id, any(application) AS application, stream, uniqExact(event_id) AS n
		FROM %s.events WHERE %s
		GROUP BY application_id, stream ORDER BY application_id, stream`, c.database, where)
	var out []ExportGroup
	err := c.query(ctx, sql, params, func(line []byte) error {
		var r struct {
			ApplicationID string `json:"application_id"`
			Application   string `json:"application"`
			Stream        string `json:"stream"`
			N             int64  `json:"n"`
		}
		if err := json.Unmarshal(line, &r); err != nil {
			return err
		}
		out = append(out, ExportGroup{ApplicationID: r.ApplicationID, Application: r.Application, Stream: r.Stream, Rows: r.N})
		return nil
	})
	return out, err
}

// ExportFile streams rows [offset, offset+limit) of one application stream in
// the window, as one file in the shape's format (Parquet with ZSTD, or gzipped
// CSV), to fn. Rows are ordered by arrival and each event appears once. timeout
// bounds the whole query (0: no limit).
func (c *ClickHouse) ExportFile(ctx context.Context, w ExportWindow, shape ExportShape, applicationID, stream string,
	offset, limit int64, timeout time.Duration, fn func(io.Reader) error) error {
	sql, params, err := c.exportSelect(w, shape, applicationID, stream, offset, limit)
	if err != nil {
		return err
	}
	if shape.Format == ExportCSV {
		return c.exportCSV(ctx, sql, params, timeout, fn)
	}
	sql += " FORMAT Parquet"

	settings := map[string]string{
		"readonly": "2",
		"output_format_parquet_compression_method":               "zstd",
		"output_format_parquet_string_as_string":                 "1",
		"output_format_parquet_datetime_as_uint32":               "0",
		"output_format_parquet_use_custom_encoder":               "1",
		"output_format_parquet_row_group_size":                   "100000",
		"output_format_parquet_fixed_string_as_fixed_byte_array": "0",
	}
	if timeout > 0 {
		settings["max_execution_time"] = strconv.FormatFloat(timeout.Seconds(), 'f', 0, 64)
	}
	resp, err := c.do(ctx, sql, params, settings, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return fn(resp.Body)
}

// exportCSV runs sql as CSV with a header row and gzips it on the way to fn.
// NULL is an empty field; strings are always quoted, so an empty string is "".
func (c *ClickHouse) exportCSV(ctx context.Context, sql string, params map[string]string, timeout time.Duration,
	fn func(io.Reader) error) error {
	settings := map[string]string{
		"readonly":                           "2",
		"format_csv_null_representation":     "",
		"output_format_csv_crlf_end_of_line": "0",
	}
	if timeout > 0 {
		settings["max_execution_time"] = strconv.FormatFloat(timeout.Seconds(), 'f', 0, 64)
	}
	resp, err := c.do(ctx, sql+" FORMAT CSVWithNames", params, settings, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	pr, pw := io.Pipe()
	go func() {
		zw := gzip.NewWriter(pw)
		if _, err := io.Copy(zw, resp.Body); err != nil {
			// Never io.ErrUnexpectedEOF itself: an uploader takes that as a short
			// last part and would store a cut-off file. No gzip trailer either.
			pw.CloseWithError(fmt.Errorf("read clickhouse csv: %w", err))
			return
		}
		pw.CloseWithError(zw.Close())
	}()
	err = fn(pr)
	pr.CloseWithError(io.ErrClosedPipe) // stops the copy when fn returned early
	return err
}

// Retention and exports: the export-worker records, after every pass, the
// oldest point any running export has not written yet (nil: no export runs).
// Expire keeps app events received from then on (dropExpired).

const exportHoldKey = "export-worker"

func clickhouseExportHoldDDL(db string) string {
	return `CREATE TABLE IF NOT EXISTS ` + db + `.export_hold (
	worker     LowCardinality(String),
	hold_until Nullable(DateTime64(6, 'UTC')),
	updated_at DateTime64(6, 'UTC')
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY worker`
}

// SetExportHold records that app events received at or after until are not
// exported yet. nil clears the hold.
func (c *ClickHouse) SetExportHold(ctx context.Context, until *time.Time) error {
	value := "NULL"
	params := map[string]string{"worker": exportHoldKey}
	if until != nil {
		value = "{until:DateTime64(6, 'UTC')}"
		params["until"] = chTime(*until)
	}
	return c.exec(ctx, "INSERT INTO "+c.database+".export_hold (worker, hold_until, updated_at) VALUES ({worker:String}, "+
		value+", now64(6))", params, nil)
}

// exportHold returns the recorded hold, nil when there is none or it was last
// written before notBefore (the export-worker was removed or has stopped: a hold
// must not keep data longer for ever).
func (c *ClickHouse) exportHold(ctx context.Context, notBefore time.Time) (*time.Time, error) {
	var out *time.Time
	err := c.query(ctx, `SELECT toInt64(toUnixTimestamp64Micro(assumeNotNull(h))) AS us, isNull(h) AS none
		FROM (SELECT argMax(tuple(hold_until), updated_at).1 AS h, max(updated_at) AS at, count() AS n FROM `+c.database+`.export_hold)
		WHERE n > 0 AND at >= {since:DateTime64(6, 'UTC')}`,
		map[string]string{"since": chTime(notBefore)}, func(line []byte) error {
			var r struct {
				US   int64 `json:"us"`
				None uint8 `json:"none"`
			}
			if err := json.Unmarshal(line, &r); err != nil {
				return err
			}
			if r.None == 0 {
				t := time.UnixMicro(r.US).UTC()
				out = &t
			}
			return nil
		})
	return out, err
}

// newestReceived is the latest received_at of exportable app events in one
// events partition (zero when it has none).
func (c *ClickHouse) newestReceived(ctx context.Context, partitionID string) (time.Time, error) {
	us, err := c.queryInt(ctx, `SELECT toInt64(toUnixTimestamp64Micro(max(received_at))) AS n FROM `+c.database+
		`.events WHERE _partition_id = {pid:String} AND application_id != '' AND NOT startsWith(stream, 'meteor.')`,
		map[string]string{"pid": partitionID})
	if err != nil || us <= 0 {
		return time.Time{}, err
	}
	return time.UnixMicro(us).UTC(), nil
}

// exportSelect is the export query without its output format.
func (c *ClickHouse) exportSelect(w ExportWindow, shape ExportShape, applicationID, stream string,
	offset, limit int64) (string, map[string]string, error) {
	where, params := exportWhere(w)
	params["app"] = chString(applicationID)
	params["stream"] = chString(stream)
	extra, err := shape.selectList(params)
	if err != nil {
		return "", nil, err
	}
	return fmt.Sprintf(`SELECT event_id, organization_id, application_id, toString(application) AS application,
			nullIf(device_id, '') AS device_id, toString(environment) AS environment, toString(stream) AS stream,
			toString(type) AS type, ts, received_at, seq, schema_version%s
		FROM %s.events
		WHERE %s AND application_id = {app:String} AND stream = {stream:String}
		ORDER BY received_at, event_id
		LIMIT 1 BY event_id
		LIMIT %d OFFSET %d
		`, extra, c.database, where, limit, offset), params, nil
}
