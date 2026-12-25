package api

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"

	"meteorcloud/dataplane/internal/storage"
	"meteorcloud/dataplane/internal/streams"
)

// appField is a field path as app_metrics stores it: one or two segments.
var appField = regexp.MustCompile(`^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)?$`)

// maxAppStreamsWindow bounds how far back discovery looks.
const maxAppStreamsWindow = 90 * 24 * time.Hour

// handleInternalAppStreams lists the app streams and numeric fields a device sent,
// for the control plane, which has already checked that the caller may read it.
//
// GET /internal/v1/organizations/{org}/devices/{device}/app-streams?since=RFC3339
func (s *Server) handleInternalAppStreams(w http.ResponseWriter, r *http.Request) {
	orgID, devID, ok := orgAndDevice(w, r)
	if !ok {
		return
	}
	now := time.Now().UTC()
	q := storage.AppStreamsQuery{OrganizationID: orgID, DeviceID: devID, Since: now.Add(-7 * 24 * time.Hour)}
	if v := r.URL.Query().Get("since"); v != "" {
		t, err := parseTime(v)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_parameter", "since: "+err.Error())
			return
		}
		q.Since = t
	}
	if now.Sub(q.Since) > maxAppStreamsWindow {
		q.Since = now.Add(-maxAppStreamsWindow)
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	res, err := storage.QueryAppStreams(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"organization_id": orgID,
		"device_id":       devID,
		"since":           q.Since.Format(time.RFC3339Nano),
		"streams":         res.Streams,
		"more_streams":    res.MoreStreams,
	})
}

// handleInternalAppMetrics serves bucketed series of fields of one app stream.
//
// GET /internal/v1/organizations/{org}/devices/{device}/app-metrics
//
//	?application_id=UUID&stream=energy.metrics&fields=soc_percent,phases.l1
//	&start=RFC3339&end=RFC3339  window (default: the last hour)
//	&bucket=1m                  bucket width (default 1m)
func (s *Server) handleInternalAppMetrics(w http.ResponseWriter, r *http.Request) {
	q, ok := parseAppMetricsQuery(w, r)
	if !ok {
		return
	}
	bucket := r.URL.Query().Get("bucket")
	if bucket == "" {
		bucket = "1m"
	}
	var err error
	if q.Bucket, err = parseBucket(bucket); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "bucket: "+err.Error())
		return
	}
	if buckets := int(q.End.Sub(q.Start)/q.Bucket) + 1; buckets > s.opts.QueryMaxBuckets {
		writeError(w, http.StatusBadRequest, "too_many_buckets",
			fmt.Sprintf("This window and bucket size give %d buckets; the limit is %d.", buckets, s.opts.QueryMaxBuckets))
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), s.opts.QueryTimeout)
	defer cancel()
	series, err := storage.QueryAppMetrics(ctx, s.store, q)
	if err != nil {
		s.appMetricsFailed(w, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"organization_id": q.OrganizationID,
		"device_id":       q.DeviceID,
		"application_id":  q.ApplicationID,
		"stream":          q.Stream,
		"start":           q.Start.Format(time.RFC3339Nano),
		"end":             q.End.Format(time.RFC3339Nano),
		"bucket_seconds":  int(q.Bucket.Seconds()),
		"series":          series,
	})
}

func (s *Server) appMetricsFailed(w http.ResponseWriter, err error) {
	if errors.Is(err, storage.ErrAppMetricsUnsupported) {
		writeError(w, http.StatusNotImplemented, "not_supported",
			"App charts need the ClickHouse or PostgreSQL event store. This data plane keeps events in memory.")
		return
	}
	s.queryFailed(w, err)
}

// orgAndDevice reads the {org} and {device} path values as UUIDs.
func orgAndDevice(w http.ResponseWriter, r *http.Request) (string, string, bool) {
	orgID, err := uuid.Parse(r.PathValue("org"))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "org: must be a UUID")
		return "", "", false
	}
	devID, err := uuid.Parse(r.PathValue("device"))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "device: must be a UUID")
		return "", "", false
	}
	return orgID.String(), devID.String(), true
}

// appMetricsDownloadTimeout bounds one download, queries and transfer together.
const appMetricsDownloadTimeout = 5 * time.Minute

// maxAppMetricsDownloadWindow bounds the window of one download.
const maxAppMetricsDownloadWindow = 31 * 24 * time.Hour

// handleInternalAppMetricsCSV serves the raw values of fields of one app stream
// as CSV: a "time" column (UTC), then one column per field, one row per event.
//
// GET /internal/v1/organizations/{org}/devices/{device}/app-metrics.csv
//
//	?application_id=UUID&stream=energy.metrics&fields=soc_percent,phases.l1
//	&start=RFC3339&end=RFC3339  window (default: the last hour, at most 31 days)
func (s *Server) handleInternalAppMetricsCSV(w http.ResponseWriter, r *http.Request) {
	q, ok := parseAppMetricsQuery(w, r)
	if !ok {
		return
	}
	if q.End.Sub(q.Start) > maxAppMetricsDownloadWindow {
		writeError(w, http.StatusBadRequest, "invalid_parameter", "start: the window is at most 31 days")
		return
	}
	// The store bounds its queries itself; this bounds sending the file as well.
	ctx, cancel := context.WithTimeout(r.Context(), appMetricsDownloadTimeout)
	defer cancel()
	wrote := false
	err := storage.AppMetricsCSV(ctx, s.store, q, func(body io.Reader) error {
		// The context does not interrupt a write the receiver stopped reading.
		if deadline, ok := ctx.Deadline(); ok {
			_ = http.NewResponseController(w).SetWriteDeadline(deadline)
		}
		w.Header().Set("Content-Type", "text/csv; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(http.StatusOK)
		wrote = true
		_, err := io.Copy(w, body)
		return err
	})
	switch {
	case err == nil:
	case wrote:
		// The status is sent; cut the response so the client sees an incomplete body.
		s.log.Warn("app metrics download cut off", "error", err)
		panic(http.ErrAbortHandler)
	case errors.Is(err, storage.ErrTooManyRows):
		writeError(w, http.StatusRequestEntityTooLarge, "too_many_rows",
			fmt.Sprintf("This window holds more than %d values; pick a shorter range.", storage.AppMetricsDownloadMaxRows))
	default:
		s.appMetricsFailed(w, err)
	}
}

// parseAppMetricsQuery reads org, device, application_id, stream, fields, start
// and end, answering 400 itself when one is invalid.
func parseAppMetricsQuery(w http.ResponseWriter, r *http.Request) (storage.AppMetricsQuery, bool) {
	orgID, devID, ok := orgAndDevice(w, r)
	if !ok {
		return storage.AppMetricsQuery{}, false
	}
	qs := r.URL.Query()
	bad := func(param, msg string) (storage.AppMetricsQuery, bool) {
		writeError(w, http.StatusBadRequest, "invalid_parameter", param+": "+msg)
		return storage.AppMetricsQuery{}, false
	}
	appID, err := uuid.Parse(qs.Get("application_id"))
	if err != nil {
		return bad("application_id", "must be a UUID")
	}
	stream := qs.Get("stream")
	if err := streams.ValidateName(stream); err != nil || streams.IsReserved(stream) {
		return bad("stream", "must be an application stream name")
	}
	q := storage.AppMetricsQuery{OrganizationID: orgID, DeviceID: devID, ApplicationID: appID.String(), Stream: stream}
	raw := qs.Get("fields")
	if raw == "" {
		return bad("fields", "name at least one field")
	}
	fields := strings.Split(raw, ",")
	if len(fields) > maxDeviceMetricNames {
		return bad("fields", fmt.Sprintf("at most %d fields", maxDeviceMetricNames))
	}
	seen := map[string]bool{}
	for _, f := range fields {
		if len(f) > storage.AppMetricsMaxFieldLen || !appField.MatchString(f) {
			return bad("fields", "a field is 1-64 characters of A-Z a-z 0-9 _ -, with at most one '.' for a nested key")
		}
		if !seen[f] {
			seen[f] = true
			q.Fields = append(q.Fields, f)
		}
	}
	q.End = time.Now().UTC()
	if v := qs.Get("end"); v != "" {
		if q.End, err = parseTime(v); err != nil {
			return bad("end", err.Error())
		}
	}
	q.Start = q.End.Add(-time.Hour)
	if v := qs.Get("start"); v != "" {
		if q.Start, err = parseTime(v); err != nil {
			return bad("start", err.Error())
		}
	}
	if !q.End.After(q.Start) {
		return bad("end", "must be after start")
	}
	return q, true
}
