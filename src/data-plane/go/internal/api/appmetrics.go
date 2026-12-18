package api

import (
	"context"
	"errors"
	"fmt"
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
	orgID, devID, ok := orgAndDevice(w, r)
	if !ok {
		return
	}
	qs := r.URL.Query()
	bad := func(param, msg string) {
		writeError(w, http.StatusBadRequest, "invalid_parameter", param+": "+msg)
	}
	appID, err := uuid.Parse(qs.Get("application_id"))
	if err != nil {
		bad("application_id", "must be a UUID")
		return
	}
	stream := qs.Get("stream")
	if err := streams.ValidateName(stream); err != nil || streams.IsReserved(stream) {
		bad("stream", "must be an application stream name")
		return
	}
	q := storage.AppMetricsQuery{OrganizationID: orgID, DeviceID: devID, ApplicationID: appID.String(), Stream: stream}
	raw := qs.Get("fields")
	if raw == "" {
		bad("fields", "name at least one field")
		return
	}
	fields := strings.Split(raw, ",")
	if len(fields) > maxDeviceMetricNames {
		bad("fields", fmt.Sprintf("at most %d fields", maxDeviceMetricNames))
		return
	}
	seen := map[string]bool{}
	for _, f := range fields {
		if len(f) > storage.AppMetricsMaxFieldLen || !appField.MatchString(f) {
			bad("fields", "a field is 1-64 characters of A-Z a-z 0-9 _ -, with at most one '.' for a nested key")
			return
		}
		if !seen[f] {
			seen[f] = true
			q.Fields = append(q.Fields, f)
		}
	}
	q.End = time.Now().UTC()
	if v := qs.Get("end"); v != "" {
		if q.End, err = parseTime(v); err != nil {
			bad("end", err.Error())
			return
		}
	}
	q.Start = q.End.Add(-time.Hour)
	if v := qs.Get("start"); v != "" {
		if q.Start, err = parseTime(v); err != nil {
			bad("start", err.Error())
			return
		}
	}
	if !q.End.After(q.Start) {
		bad("end", "must be after start")
		return
	}
	bucket := qs.Get("bucket")
	if bucket == "" {
		bucket = "1m"
	}
	if q.Bucket, err = parseBucket(bucket); err != nil {
		bad("bucket", err.Error())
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
			"App charts need the ClickHouse event store. This data plane stores events in PostgreSQL.")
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
