package storage

import (
	"context"
	"errors"
	"io"
	"time"
)

// App metrics: numeric fields of the data that applications on devices publish
// to their own streams (for example energy.metrics {"soc_percent": 87}), so the
// console can chart them like the agent's device metrics. A series is one
// application + stream + field path ("soc_percent", "phases.l1").

// ErrAppMetricsUnsupported is returned by stores without an app metrics table.
var ErrAppMetricsUnsupported = errors.New("app charts need the ClickHouse event store")

const (
	// AppMetricsMaxFields is the most fields one event contributes.
	AppMetricsMaxFields = 64
	// AppMetricsMaxFieldLen is the longest field path kept.
	AppMetricsMaxFieldLen = 64
	// AppStreamsMax and AppStreamFieldsMax bound what discovery returns per device. The
	// console searches in this list, so a stream has room for two full events.
	AppStreamsMax      = 20
	AppStreamFieldsMax = 2 * AppMetricsMaxFields
)

// AppStream is one stream an application on a device has sent numeric fields on.
type AppStream struct {
	ApplicationID string   `json:"application_id"`
	Application   string   `json:"application"`
	Stream        string   `json:"stream"`
	Fields        []string `json:"fields"`
	// Latest is the newest value of each field, in the order of Fields.
	Latest     []FieldValue `json:"latest"`
	MoreFields int          `json:"more_fields"` // fields left out past AppStreamFieldsMax
	LastSeen   time.Time    `json:"last_seen"`
}

// FieldValue is a value a field had at a moment.
type FieldValue struct {
	Value float64   `json:"value"`
	At    time.Time `json:"at"`
}

// AppStreamsQuery lists the app streams of one device seen since Since.
type AppStreamsQuery struct {
	OrganizationID string
	DeviceID       string
	Since          time.Time
}

// AppStreamsResult is what discovery returns; MoreStreams counts streams left out.
type AppStreamsResult struct {
	Streams     []AppStream `json:"streams"`
	MoreStreams int         `json:"more_streams"`
}

// AppMetricsQuery selects bucketed series of fields of one app stream on one device.
type AppMetricsQuery struct {
	OrganizationID string
	DeviceID       string
	ApplicationID  string
	Stream         string
	Fields         []string
	Start, End     time.Time
	Bucket         time.Duration
}

// AppMetricsReader is implemented by stores with an app metrics table (ClickHouse).
type AppMetricsReader interface {
	AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error)
	AppMetrics(ctx context.Context, q AppMetricsQuery) ([]MetricSeries, error)
}

// QueryAppStreams lists app streams, or returns ErrAppMetricsUnsupported.
func QueryAppStreams(ctx context.Context, store EventStore, q AppStreamsQuery) (AppStreamsResult, error) {
	r, ok := store.(AppMetricsReader)
	if !ok {
		return AppStreamsResult{}, ErrAppMetricsUnsupported
	}
	return r.AppStreams(ctx, q)
}

// QueryAppMetrics returns one series per requested field, in the order asked,
// with an empty series for a field that has no samples.
func QueryAppMetrics(ctx context.Context, store EventStore, q AppMetricsQuery) ([]MetricSeries, error) {
	if q.Bucket < time.Second {
		return nil, errors.New("bucket is too small")
	}
	r, ok := store.(AppMetricsReader)
	if !ok {
		return nil, ErrAppMetricsUnsupported
	}
	got, err := r.AppMetrics(ctx, q)
	if err != nil {
		return nil, err
	}
	return orderSeries(q.Fields, got), nil
}

// AppStreams lets a Split store use its event store's app metrics table.
func (s *Split) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	return QueryAppStreams(ctx, s.Events, q)
}

// AppMetrics lets a Split store use its event store's app metrics table.
func (s *Split) AppMetrics(ctx context.Context, q AppMetricsQuery) ([]MetricSeries, error) {
	return QueryAppMetrics(ctx, s.Events, q)
}

// AppMetricsDownloadMaxRows is the most rows one download returns.
const AppMetricsDownloadMaxRows = 1_000_000

// ErrTooManyRows means a download would return more than AppMetricsDownloadMaxRows.
var ErrTooManyRows = errors.New("too many rows")

// AppMetricsCSVReader is implemented by stores that can write raw app metric
// values as CSV (ClickHouse).
type AppMetricsCSVReader interface {
	AppMetricsCSV(ctx context.Context, q AppMetricsQuery, fn func(io.Reader) error) error
}

// AppMetricsCSV writes the raw values of q's fields (q.Bucket is ignored) as CSV
// with a header row to fn: one row per event, a "time" column, then one column
// per field, empty where the event did not have it. It refuses with
// ErrTooManyRows before writing anything when the window holds more than
// AppMetricsDownloadMaxRows events.
func AppMetricsCSV(ctx context.Context, store EventStore, q AppMetricsQuery, fn func(io.Reader) error) error {
	r, ok := store.(AppMetricsCSVReader)
	if !ok {
		return ErrAppMetricsUnsupported
	}
	return r.AppMetricsCSV(ctx, q, fn)
}

// AppMetricsCSV lets a Split store use its event store's app metrics table.
func (s *Split) AppMetricsCSV(ctx context.Context, q AppMetricsQuery, fn func(io.Reader) error) error {
	return AppMetricsCSV(ctx, s.Events, q, fn)
}

// appMetricsCSVColumns names the CSV columns of fields: each field's own name,
// prefixed with "field_" as often as needed so none clashes with the "time"
// column or another field's column.
func appMetricsCSVColumns(fields []string) []string {
	used := map[string]bool{"time": true}
	for _, f := range fields {
		used[f] = true
	}
	out := make([]string, len(fields))
	taken := map[string]bool{"time": true}
	for i, f := range fields {
		name := f
		for taken[name] || (name != f && used[name]) {
			name = "field_" + name
		}
		taken[name] = true
		out[i] = name
	}
	return out
}
