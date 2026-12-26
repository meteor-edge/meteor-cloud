package api

import (
	"context"
	"fmt"
	"net/http"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/storage"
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
//	{"device_ids": [...], "since": RFC3339, "search": "motor temp"}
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
	}
	if !decodeBody(w, r, metricsBodyLimit, &body) {
		return
	}
	now := time.Now().UTC()
	q := storage.MetricCatalogQuery{OrganizationID: orgID.String(), Since: now.Add(-7 * 24 * time.Hour),
		Search: storage.SearchTerms(body.Search)}
	if len(body.Search) > 200 {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "search: at most 200 characters")
		return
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
