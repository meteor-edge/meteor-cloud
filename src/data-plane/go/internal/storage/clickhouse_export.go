package storage

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strconv"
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

// ExportColumns are the Parquet columns, in order (contract: docs/data-plane/exports.md).
var ExportColumns = []string{
	"event_id", "organization_id", "application_id", "application", "device_id", "environment",
	"stream", "type", "ts", "received_at", "seq", "schema_version", "data",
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

// ExportParquet streams rows [offset, offset+limit) of one application stream in
// the window, as one Parquet file (ZSTD), to fn. Rows are ordered by arrival and
// each event appears once. timeout bounds the whole query (0: no limit).
func (c *ClickHouse) ExportParquet(ctx context.Context, w ExportWindow, applicationID, stream string,
	offset, limit int64, timeout time.Duration, fn func(io.Reader) error) error {
	where, params := exportWhere(w)
	params["app"] = chString(applicationID)
	params["stream"] = chString(stream)
	sql := fmt.Sprintf(`SELECT event_id, organization_id, application_id, toString(application) AS application,
			nullIf(device_id, '') AS device_id, toString(environment) AS environment, toString(stream) AS stream,
			toString(type) AS type, ts, received_at, seq, schema_version, data
		FROM %s.events
		WHERE %s AND application_id = {app:String} AND stream = {stream:String}
		ORDER BY received_at, event_id
		LIMIT 1 BY event_id
		LIMIT %d OFFSET %d
		FORMAT Parquet`, c.database, where, limit, offset)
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
