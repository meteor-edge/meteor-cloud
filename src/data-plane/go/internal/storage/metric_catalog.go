package storage

import (
	"context"
	"time"
)

// Metric catalog: which numbers an organization's devices report, whatever sent
// them, so people can pick a metric without knowing which device to look at.

// Where a metric comes from.
const (
	MetricSourceDevice = "device" // the agent's own readings (device_metrics)
	MetricSourceApp    = "app"    // fields of an application's stream (app_metrics)
)

// MetricCatalogMax is the most metrics one catalog answer lists.
const MetricCatalogMax = 2000

// MetricRef names one metric. ApplicationID and Stream are empty for device metrics.
type MetricRef struct {
	Source        string `json:"source"`
	ApplicationID string `json:"application_id"`
	Stream        string `json:"stream"`
	Name          string `json:"name"`
}

// CatalogMetric is one metric and how many devices report it.
type CatalogMetric struct {
	MetricRef
	Application string    `json:"application"` // slug the events were sent with
	Devices     int64     `json:"devices"`
	LastSeen    time.Time `json:"last_seen"`
}

// MetricCatalogQuery lists metrics seen since Since.
type MetricCatalogQuery struct {
	OrganizationID string
	DeviceIDs      []string // nil: every device; empty but not nil: none
	Since          time.Time
	Source         string   // MetricSourceDevice or MetricSourceApp; empty: both
	ApplicationID  string   // empty: every application
	Search         []string // every term must be in the name, stream or application
}

// MetricCatalogResult is the metrics on most devices first; More counts those left out.
type MetricCatalogResult struct {
	Metrics []CatalogMetric `json:"metrics"`
	More    int             `json:"more"`
}

// MetricCatalogReader is implemented by stores that keep the catalog (ClickHouse).
type MetricCatalogReader interface {
	MetricCatalog(ctx context.Context, q MetricCatalogQuery) (MetricCatalogResult, error)
}

// QueryMetricCatalog lists metrics, or returns ErrAppMetricsUnsupported.
func QueryMetricCatalog(ctx context.Context, store EventStore, q MetricCatalogQuery) (MetricCatalogResult, error) {
	r, ok := store.(MetricCatalogReader)
	if !ok {
		return MetricCatalogResult{}, ErrAppMetricsUnsupported
	}
	if q.DeviceIDs != nil && len(q.DeviceIDs) == 0 {
		return MetricCatalogResult{Metrics: []CatalogMetric{}}, nil
	}
	return r.MetricCatalog(ctx, q)
}

// MetricCatalog lets a Split store use its event store's catalog.
func (s *Split) MetricCatalog(ctx context.Context, q MetricCatalogQuery) (MetricCatalogResult, error) {
	return QueryMetricCatalog(ctx, s.Events, q)
}
