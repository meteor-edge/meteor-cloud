package storage

import (
	"context"
	"errors"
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
	// AppStreamsMax and AppStreamFieldsMax bound what discovery returns per device.
	AppStreamsMax      = 20
	AppStreamFieldsMax = 32
)

// AppStream is one stream an application on a device has sent numeric fields on.
type AppStream struct {
	ApplicationID string    `json:"application_id"`
	Application   string    `json:"application"`
	Stream        string    `json:"stream"`
	Fields        []string  `json:"fields"`
	MoreFields    int       `json:"more_fields"` // fields left out past AppStreamFieldsMax
	LastSeen      time.Time `json:"last_seen"`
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

// groupAppStreams turns (application, stream, field) rows, most recent first,
// into streams with at most AppStreamsMax streams of AppStreamFieldsMax fields.
func groupAppStreams(rows []appStreamRow) AppStreamsResult {
	res := AppStreamsResult{Streams: []AppStream{}}
	index := map[[2]string]int{}
	for _, r := range rows {
		key := [2]string{r.ApplicationID, r.Stream}
		i, ok := index[key]
		if !ok {
			if len(res.Streams) >= AppStreamsMax {
				index[key] = -1
				res.MoreStreams++
				continue
			}
			i = len(res.Streams)
			index[key] = i
			res.Streams = append(res.Streams, AppStream{ApplicationID: r.ApplicationID, Application: r.Application,
				Stream: r.Stream, Fields: []string{}, LastSeen: r.LastSeen})
		}
		if i < 0 {
			continue
		}
		s := &res.Streams[i]
		if r.LastSeen.After(s.LastSeen) {
			s.LastSeen = r.LastSeen
		}
		if len(s.Fields) >= AppStreamFieldsMax {
			s.MoreFields++
			continue
		}
		s.Fields = append(s.Fields, r.Field)
	}
	return res
}

type appStreamRow struct {
	ApplicationID, Application, Stream, Field string
	LastSeen                                  time.Time
}

// AppStreams lets a Split store use its event store's app metrics table.
func (s *Split) AppStreams(ctx context.Context, q AppStreamsQuery) (AppStreamsResult, error) {
	return QueryAppStreams(ctx, s.Events, q)
}

// AppMetrics lets a Split store use its event store's app metrics table.
func (s *Split) AppMetrics(ctx context.Context, q AppMetricsQuery) ([]MetricSeries, error) {
	return QueryAppMetrics(ctx, s.Events, q)
}
