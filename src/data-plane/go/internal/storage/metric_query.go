package storage

import (
	"context"
	"fmt"
	"time"
)

// Metric queries over several devices, for dashboard panels.

const (
	// MetricQueryMaxMetrics is the most metrics one query names.
	MetricQueryMaxMetrics = 8
	// MetricQueryMaxSeries is the most series one query returns.
	MetricQueryMaxSeries = 20
)

// MetricsQuery selects bucketed series of several metrics on several devices.
type MetricsQuery struct {
	OrganizationID string
	DeviceIDs      []string
	Metrics        []MetricRef
	Start, End     time.Time
	Bucket         time.Duration
	// Combine answers one series per metric over all devices: avg is the mean of
	// the devices' averages (each device counts once, however often it reports),
	// min and max are the lowest and highest value of any device.
	Combine bool
}

// DeviceSeries is one metric on one device, or over all devices (DeviceID "").
// Metric is the index in MetricsQuery.Metrics.
type DeviceSeries struct {
	Metric   int           `json:"metric"`
	DeviceID string        `json:"device_id"`
	Points   []MetricPoint `json:"points"`
}

// LatestQuery selects the newest value of several metrics on several devices,
// leaving out values older than Since. With Until it is the newest value before
// that moment, read from the history: for a device reading more than two days
// before Until that is the average of its last hour.
type LatestQuery struct {
	OrganizationID string
	DeviceIDs      []string
	Metrics        []MetricRef
	Since          time.Time
	Until          time.Time // zero: now
}

// LatestValue is the newest value of one metric on one device.
type LatestValue struct {
	Metric   int       `json:"metric"`
	DeviceID string    `json:"device_id"`
	Value    float64   `json:"value"`
	At       time.Time `json:"at"`
}

// WindowValue is what one device reported of one metric in a window that ends now.
// First and Last are its oldest and newest value in it.
type WindowValue struct {
	Metric   int       `json:"metric"`
	DeviceID string    `json:"device_id"`
	First    float64   `json:"first"`
	Last     float64   `json:"last"`
	FirstAt  time.Time `json:"first_at"`
	LastAt   time.Time `json:"last_at"`
	Avg      float64   `json:"avg"`
	Min      float64   `json:"min"`
	Max      float64   `json:"max"`
	Count    int64     `json:"count"`
}

// MaxWindow bounds a WindowValues query: the longest window a rule may use.
const MaxWindow = 24 * time.Hour

// MetricsReader is implemented by stores with metric tables (ClickHouse).
type MetricsReader interface {
	Metrics(ctx context.Context, q MetricsQuery) ([]DeviceSeries, error)
	LatestValues(ctx context.Context, q LatestQuery) ([]LatestValue, error)
	WindowValues(ctx context.Context, q LatestQuery) ([]WindowValue, error)
}

// QueryMetrics returns the series that have points, by metric, then device.
func QueryMetrics(ctx context.Context, store EventStore, q MetricsQuery) ([]DeviceSeries, error) {
	if q.Bucket < time.Second {
		return nil, fmt.Errorf("bucket is too small")
	}
	r, ok := store.(MetricsReader)
	if !ok {
		return nil, ErrAppMetricsUnsupported
	}
	if len(q.DeviceIDs) == 0 || len(q.Metrics) == 0 {
		return []DeviceSeries{}, nil
	}
	return r.Metrics(ctx, q)
}

// QueryLatestValues returns the newest values, by metric, then device.
func QueryLatestValues(ctx context.Context, store EventStore, q LatestQuery) ([]LatestValue, error) {
	r, ok := store.(MetricsReader)
	if !ok {
		return nil, ErrAppMetricsUnsupported
	}
	if len(q.DeviceIDs) == 0 || len(q.Metrics) == 0 {
		return []LatestValue{}, nil
	}
	return r.LatestValues(ctx, q)
}

// Metrics lets a Split store use its event store's metric tables.
func (s *Split) Metrics(ctx context.Context, q MetricsQuery) ([]DeviceSeries, error) {
	return QueryMetrics(ctx, s.Events, q)
}

// LatestValues lets a Split store use its event store's metric tables.
func (s *Split) LatestValues(ctx context.Context, q LatestQuery) ([]LatestValue, error) {
	return QueryLatestValues(ctx, s.Events, q)
}

// QueryWindowValues sums up what each device reported since q.Since, by metric, then
// device. q.Until is not used.
func QueryWindowValues(ctx context.Context, store EventStore, q LatestQuery) ([]WindowValue, error) {
	r, ok := store.(MetricsReader)
	if !ok {
		return nil, ErrAppMetricsUnsupported
	}
	if len(q.DeviceIDs) == 0 || len(q.Metrics) == 0 {
		return []WindowValue{}, nil
	}
	return r.WindowValues(ctx, q)
}

// WindowValues lets a Split store use its event store's metric tables.
func (s *Split) WindowValues(ctx context.Context, q LatestQuery) ([]WindowValue, error) {
	return QueryWindowValues(ctx, s.Events, q)
}
