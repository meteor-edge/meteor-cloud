package api

import (
	"context"
	"fmt"
	"net/http"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/storage"
	"meteorcloud/dataplane/internal/streams"
)

// maxMetricsDevices bounds the devices one request may name.
const maxMetricsDevices = 5000

// metricsBodyLimit fits maxMetricsDevices UUIDs.
const metricsBodyLimit = 512 << 10

// handleInternalMetricCatalog lists the metrics an organization's devices
// report, for the control plane, which passes the devices the caller may read.
//
// POST /internal/v1/organizations/{org}/metrics/catalog
//
//	{"device_ids": [...], "since": RFC3339, "search": "motor temp", "source": "app", "application_id": "<uuid>"}
//
// Without device_ids it covers every device. since defaults to the last 7 days.
func (s *Server) handleInternalMetricCatalog(w http.ResponseWriter, r *http.Request) {
	orgID, err := uuid.Parse(r.PathValue("org"))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "org: must be a UUID")
		return
	}
	var body struct {
		DeviceIDs *[]string `json:"device_ids"`
		Since     string    `json:"since"`
		Search    string    `json:"search"`
		Source    string    `json:"source"`
		AppID     string    `json:"application_id"`
	}
	if !decodeBody(w, r, metricsBodyLimit, &body) {
		return
	}
	now := time.Now().UTC()
	q := storage.MetricCatalogQuery{OrganizationID: orgID.String(), Since: now.Add(-7 * 24 * time.Hour),
		Search: storage.SearchTerms(body.Search)}
	if utf8.RuneCountInString(body.Search) > 200 {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "search: at most 200 characters")
		return
	}
	switch q.Source = body.Source; q.Source {
	case "", storage.MetricSourceDevice, storage.MetricSourceApp:
	default:
		writeError(w, http.StatusBadRequest, "invalid_parameter", "source: must be device or app")
		return
	}
	if body.AppID != "" {
		app, err := uuid.Parse(body.AppID)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_parameter", "application_id: must be a UUID")
			return
		}
		q.ApplicationID = app.String()
	}
	if body.Since != "" {
		if q.Since, err = parseTime(body.Since); err != nil {
			writeError(w, http.StatusBadRequest, "invalid_parameter", "since: "+err.Error())
			return
		}
	}
	if oldest := now.Add(-maxAppStreamsWindow); q.Since.Before(oldest) {
		q.Since = oldest
	}
	if body.DeviceIDs != nil {
		if q.DeviceIDs, err = parseDeviceIDs(*body.DeviceIDs); err != nil {
			writeError(w, http.StatusBadRequest, "invalid_parameter", err.Error())
			return
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	res, err := storage.QueryMetricCatalog(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"organization_id": q.OrganizationID,
		"since":           q.Since.Format(time.RFC3339Nano),
		"metrics":         res.Metrics,
		"more":            res.More,
	})
}

// parseDeviceIDs checks and deduplicates device ids; the result is never nil.
func parseDeviceIDs(raw []string) ([]string, error) {
	if len(raw) > maxMetricsDevices {
		return nil, fmt.Errorf("device_ids: at most %d devices", maxMetricsDevices)
	}
	seen := make(map[string]bool, len(raw))
	ids := make([]string, 0, len(raw))
	for _, v := range raw {
		id, err := uuid.Parse(v)
		if err != nil {
			return nil, fmt.Errorf("device_ids: every device must be a UUID")
		}
		if !seen[id.String()] {
			seen[id.String()] = true
			ids = append(ids, id.String())
		}
	}
	return ids, nil
}

// metricsRequest is what the two metric queries below have in common.
type metricsRequest struct {
	DeviceIDs []string            `json:"device_ids"`
	Metrics   []storage.MetricRef `json:"metrics"`
}

// check validates the request in place and returns the organization.
func (b *metricsRequest) check(r *http.Request) (string, error) {
	orgID, err := uuid.Parse(r.PathValue("org"))
	if err != nil {
		return "", fmt.Errorf("org: must be a UUID")
	}
	if b.DeviceIDs, err = parseDeviceIDs(b.DeviceIDs); err != nil {
		return "", err
	}
	if len(b.Metrics) == 0 || len(b.Metrics) > storage.MetricQueryMaxMetrics {
		return "", fmt.Errorf("metrics: name 1 to %d metrics", storage.MetricQueryMaxMetrics)
	}
	for i := range b.Metrics {
		m := &b.Metrics[i]
		switch m.Source {
		case storage.MetricSourceDevice:
			if m.ApplicationID != "" || m.Stream != "" {
				return "", fmt.Errorf("metrics[%d]: a device metric has no application or stream", i)
			}
			if !metricName.MatchString(m.Name) || m.Name == storage.SnapshotMetric {
				return "", fmt.Errorf("metrics[%d].name: is not a device metric", i)
			}
		case storage.MetricSourceApp:
			id, err := uuid.Parse(m.ApplicationID)
			if err != nil {
				return "", fmt.Errorf("metrics[%d].application_id: must be a UUID", i)
			}
			m.ApplicationID = id.String()
			if err := streams.ValidateName(m.Stream); err != nil || streams.IsReserved(m.Stream) {
				return "", fmt.Errorf("metrics[%d].stream: must be an application stream name", i)
			}
			if len(m.Name) > storage.AppMetricsMaxFieldLen || !appField.MatchString(m.Name) {
				return "", fmt.Errorf("metrics[%d].name: is not a field path", i)
			}
		default:
			return "", fmt.Errorf("metrics[%d].source: must be device or app", i)
		}
	}
	return orgID.String(), nil
}

// handleInternalMetricsQuery serves bucketed series of several metrics on
// several devices, for the control plane, which has already checked that the
// caller may read every device named.
//
// POST /internal/v1/organizations/{org}/metrics/query
//
//	{"device_ids": [...], "metrics": [{"source", "application_id", "stream", "name"}],
//	 "start": RFC3339, "end": RFC3339, "bucket": "15m", "combine": false}
//
// Without combine, devices × metrics is at most storage.MetricQueryMaxSeries.
// A window older than the per-minute device metrics are kept gets buckets of
// whole hours, which is all that is left of them; bucket_seconds tells.
func (s *Server) handleInternalMetricsQuery(w http.ResponseWriter, r *http.Request) {
	var body struct {
		metricsRequest
		Start   string `json:"start"`
		End     string `json:"end"`
		Bucket  string `json:"bucket"`
		Combine bool   `json:"combine"`
	}
	if !decodeBody(w, r, metricsBodyLimit, &body) {
		return
	}
	bad := func(msg string) { writeError(w, http.StatusBadRequest, "invalid_parameter", msg) }
	orgID, err := body.check(r)
	if err != nil {
		bad(err.Error())
		return
	}
	if n := len(body.DeviceIDs) * len(body.Metrics); !body.Combine && n > storage.MetricQueryMaxSeries {
		writeError(w, http.StatusBadRequest, "too_many_series",
			fmt.Sprintf("These devices and metrics give %d series; the limit is %d.", n, storage.MetricQueryMaxSeries))
		return
	}
	q := storage.MetricsQuery{OrganizationID: orgID, DeviceIDs: body.DeviceIDs, Metrics: body.Metrics, Combine: body.Combine}
	if q.Start, err = parseTime(body.Start); err != nil {
		bad("start: " + err.Error())
		return
	}
	if q.End, err = parseTime(body.End); err != nil {
		bad("end: " + err.Error())
		return
	}
	if !q.End.After(q.Start) {
		bad("end: must be after start")
		return
	}
	if q.Bucket, err = parseBucket(body.Bucket); err != nil {
		bad("bucket: " + err.Error())
		return
	}
	q.Bucket = s.keptBucket(q)
	// Buckets start at multiples of their width; end is not part of the window.
	width := q.Bucket.Microseconds()
	if buckets := (q.End.UnixMicro()-1)/width - q.Start.UnixMicro()/width + 1; buckets > int64(s.opts.QueryMaxBuckets) {
		writeError(w, http.StatusBadRequest, "too_many_buckets",
			fmt.Sprintf("This window and bucket size give %d buckets; the limit is %d.", buckets, s.opts.QueryMaxBuckets))
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	series, err := storage.QueryMetrics(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"organization_id": orgID,
		"start":           q.Start.Format(time.RFC3339Nano),
		"end":             q.End.Format(time.RFC3339Nano),
		"bucket_seconds":  int(q.Bucket.Seconds()),
		"series":          series,
	})
}

// keptBucket rounds the bucket up to whole hours when the query names a device
// metric and starts before the oldest per-minute rows that are kept.
func (s *Server) keptBucket(q storage.MetricsQuery) time.Duration {
	days := s.opts.Retention.MetricsDays
	if days == 0 || q.Bucket%time.Hour == 0 || !q.Start.Before(time.Now().AddDate(0, 0, -days)) {
		return q.Bucket
	}
	for _, m := range q.Metrics {
		if m.Source == storage.MetricSourceDevice {
			return q.Bucket.Truncate(time.Hour) + time.Hour
		}
	}
	return q.Bucket
}

// handleInternalRetention tells the control plane how many days metrics are kept,
// so people can only pick a range that can have data. 0 is forever.
//
// GET /internal/v1/metrics/retention
func (s *Server) handleInternalRetention(w http.ResponseWriter, _ *http.Request) {
	r := s.opts.Retention
	writeJSON(w, http.StatusOK, map[string]int{
		// Long windows read the hourly summaries, also where the minutes are kept longer.
		"device_days":        r.Metrics1hDays,
		"device_minute_days": r.MetricsDays, // older readings are hourly summaries
		"app_days":           r.AppDays,
	})
}

// handleInternalMetricsLatest serves the newest value of several metrics on
// several devices, under the same terms as handleInternalMetricsQuery.
//
// POST /internal/v1/organizations/{org}/metrics/latest
//
//	{"device_ids": [...], "metrics": [...], "since": RFC3339, "until": RFC3339}
//
// until is optional: the newest value before that moment.
func (s *Server) handleInternalMetricsLatest(w http.ResponseWriter, r *http.Request) {
	var body struct {
		metricsRequest
		Since string `json:"since"`
		Until string `json:"until"`
	}
	if !decodeBody(w, r, metricsBodyLimit, &body) {
		return
	}
	orgID, err := body.check(r)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", err.Error())
		return
	}
	q := storage.LatestQuery{OrganizationID: orgID, DeviceIDs: body.DeviceIDs, Metrics: body.Metrics}
	if q.Since, err = parseTime(body.Since); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "since: "+err.Error())
		return
	}
	if body.Until != "" {
		if q.Until, err = parseTime(body.Until); err != nil {
			writeError(w, http.StatusBadRequest, "invalid_parameter", "until: "+err.Error())
			return
		}
		if !q.Until.After(q.Since) {
			writeError(w, http.StatusBadRequest, "invalid_parameter", "until: must be after since")
			return
		}
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	values, err := storage.QueryLatestValues(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"organization_id": orgID, "values": values})
}

// handleInternalMetricsWindow sums up what devices reported in a window that ends now
// (at most a day), under the same terms as handleInternalMetricsQuery. The control
// plane checks a rule against it before the rule is saved.
//
// POST /internal/v1/organizations/{org}/metrics/window
//
//	{"device_ids": [...], "metrics": [...], "since": RFC3339}
func (s *Server) handleInternalMetricsWindow(w http.ResponseWriter, r *http.Request) {
	var body struct {
		metricsRequest
		Since string `json:"since"`
	}
	if !decodeBody(w, r, metricsBodyLimit, &body) {
		return
	}
	orgID, err := body.check(r)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", err.Error())
		return
	}
	q := storage.LatestQuery{OrganizationID: orgID, DeviceIDs: body.DeviceIDs, Metrics: body.Metrics}
	if q.Since, err = parseTime(body.Since); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "since: "+err.Error())
		return
	}
	// A minute of grace for the clocks of the two planes.
	if time.Since(q.Since) > storage.MaxWindow+time.Minute {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "since: at most 24 hours ago")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	values, err := storage.QueryWindowValues(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"organization_id": orgID, "values": values})
}
