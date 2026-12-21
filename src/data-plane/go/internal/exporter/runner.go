package exporter

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"sort"
	"sync"
	"time"

	"meteorcloud/dataplane/internal/objstore"
	"meteorcloud/dataplane/internal/storage"
	"meteorcloud/dataplane/internal/streams"
)

// Source reads the rows of a window (storage.ClickHouse).
type Source interface {
	ExportGroups(ctx context.Context, w storage.ExportWindow) ([]storage.ExportGroup, error)
	ExportParquet(ctx context.Context, w storage.ExportWindow, applicationID, stream string,
		offset, limit int64, timeout time.Duration, fn func(io.Reader) error) error
}

// Bucket writes files (objstore.Client).
type Bucket interface {
	Key(rel string) string
	Upload(ctx context.Context, key string, r io.Reader, contentType string) (int64, error)
	PutObject(ctx context.Context, key string, body []byte, contentType string) error
}

// Reporter tells the control plane how far an export got (ControlPlane).
type Reporter interface {
	Snapshot(ctx context.Context) (*Snapshot, error)
	Progress(ctx context.Context, exportID string, until time.Time, rows, bytes, files int64) error
	Failure(ctx context.Context, exportID, message string) error
}

// Config tunes the runner.
type Config struct {
	// CloseDelay is how long after its end a window is exported, so late writes land first.
	CloseDelay time.Duration
	// Concurrency is how many exports run at the same time.
	Concurrency int
	// MaxWindowsPerPass bounds how many windows one export writes before others get a turn.
	MaxWindowsPerPass int
	// RowsPerFile splits a large application stream window into several files.
	RowsPerFile int64
	// QueryTimeout bounds reading one file from ClickHouse.
	QueryTimeout time.Duration
	// RetryMin and RetryMax bound the wait before a failing export is tried again.
	RetryMin, RetryMax time.Duration
}

// Runner exports due windows of every running export.
type Runner struct {
	Cfg       Config
	Source    Source
	Reporter  Reporter
	NewBucket func(Destination) (Bucket, error)
	Metrics   *Metrics
	Log       *slog.Logger
	Now       func() time.Time

	mu    sync.Mutex
	state map[string]*exportState
	snap  *Snapshot
}

type exportState struct {
	until    time.Time // everything received before this is exported (local, may be ahead of the snapshot)
	failures int
	retryAt  time.Time
}

// Run passes over all exports every interval until ctx ends.
func (r *Runner) Run(ctx context.Context, interval time.Duration) {
	t := time.NewTicker(interval)
	defer t.Stop()
	for {
		r.Pass(ctx)
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}

// Pass refreshes the snapshot and exports what is due.
func (r *Runner) Pass(ctx context.Context) {
	snap, err := r.Reporter.Snapshot(ctx)
	if err != nil {
		r.Log.Warn("export snapshot", "error", err.Error())
		r.Metrics.snapshotErrors.Inc()
		if r.snap == nil {
			return
		}
		snap = r.snap // keep running what we knew
	}
	r.snap = snap
	exports := append([]Export(nil), snap.Exports...)
	sort.Slice(exports, func(i, j int) bool { return exports[i].ID < exports[j].ID })
	r.forget(exports)
	r.Metrics.running.Set(float64(len(exports)))

	workers := max(r.Cfg.Concurrency, 1)
	sem := make(chan struct{}, workers)
	var wg sync.WaitGroup
	for i := range exports {
		e := &exports[i]
		select {
		case sem <- struct{}{}:
		case <-ctx.Done():
			wg.Wait()
			return
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer func() { <-sem }()
			r.runExport(ctx, e)
		}()
	}
	wg.Wait()
	r.updateLag(exports)
}

func (r *Runner) forget(running []Export) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.state == nil {
		r.state = map[string]*exportState{}
	}
	keep := map[string]bool{}
	for _, e := range running {
		keep[e.ID] = true
	}
	for id := range r.state {
		if !keep[id] {
			delete(r.state, id) // paused or deleted: a resume starts again from the control plane's watermark
		}
	}
}

func (r *Runner) stateOf(e *Export) *exportState {
	r.mu.Lock()
	defer r.mu.Unlock()
	st := r.state[e.ID]
	if st == nil {
		st = &exportState{}
		r.state[e.ID] = st
	}
	from := Floor(e.StartAt, e.Schedule)
	if e.ExportedUntil != nil && e.ExportedUntil.After(from) {
		from = e.ExportedUntil.UTC()
	}
	if from.After(st.until) {
		st.until = from
	}
	return st
}

// due lists the closed windows from the watermark on, at most max.
func (r *Runner) due(e *Export, st *exportState, now time.Time, limit int) []Window {
	length := Length(e.Schedule)
	var out []Window
	start := Floor(st.until, e.Schedule)
	if start.Before(st.until) { // a schedule change from hourly to daily mid-day: finish the day
		start = st.until
	}
	for len(out) < limit {
		end := Floor(start, e.Schedule).Add(length)
		if end.Add(r.Cfg.CloseDelay).After(now) {
			break
		}
		out = append(out, Window{Start: start, End: end})
		start = end
	}
	return out
}

func (r *Runner) runExport(ctx context.Context, e *Export) {
	st := r.stateOf(e)
	now := r.Now().UTC()
	if now.Before(st.retryAt) {
		return
	}
	windows := r.due(e, st, now, max(r.Cfg.MaxWindowsPerPass, 1))
	if len(windows) == 0 {
		return
	}
	bucket, err := r.NewBucket(e.Destination)
	if err != nil {
		r.fail(ctx, e, st, now, err)
		return
	}
	for _, w := range windows {
		if ctx.Err() != nil {
			return
		}
		res, err := r.exportWindow(ctx, e, bucket, w)
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			r.Metrics.windows.WithLabelValues("failed").Inc()
			r.fail(ctx, e, st, now, err)
			return
		}
		r.Metrics.windows.WithLabelValues("written").Inc()
		r.Metrics.rows.Add(float64(res.Rows))
		r.Metrics.bytes.Add(float64(res.Bytes))
		r.Metrics.files.Add(float64(len(res.Files)))
		r.mu.Lock()
		st.until, st.failures, st.retryAt = w.End, 0, time.Time{}
		r.mu.Unlock()
		// The files are written; a lost report only means the window is written again later
		// (same names, same content).
		if err := r.Reporter.Progress(ctx, e.ID, w.End, res.Rows, res.Bytes, int64(len(res.Files))); err != nil {
			if errors.Is(err, ErrExportGone) {
				return
			}
			r.Log.Warn("export progress report", "export_id", e.ID, "error", err.Error())
		}
		r.Log.Info("export window written", "export_id", e.ID, "organization_id", e.OrganizationID,
			"window_start", w.Start, "window_end", w.End, "rows", res.Rows, "files", len(res.Files))
	}
}

func (r *Runner) fail(ctx context.Context, e *Export, st *exportState, now time.Time, err error) {
	r.mu.Lock()
	st.failures++
	wait := r.Cfg.RetryMin << min(st.failures-1, 10)
	if wait <= 0 || wait > r.Cfg.RetryMax {
		wait = r.Cfg.RetryMax
	}
	st.retryAt = now.Add(wait)
	r.mu.Unlock()
	msg := UserMessage(err)
	r.Log.Warn("export window failed", "export_id", e.ID, "organization_id", e.OrganizationID,
		"error", err.Error(), "retry_in", wait.String())
	if rerr := r.Reporter.Failure(ctx, e.ID, msg); rerr != nil && !errors.Is(rerr, ErrExportGone) {
		r.Log.Warn("export failure report", "export_id", e.ID, "error", rerr.Error())
	}
}

// UserMessage is what users see for an error: the bucket's answer as it is (it is
// about their bucket), anything from our side as a generic sentence.
func UserMessage(err error) string {
	var se *objstore.Error
	if errors.As(err, &se) {
		return "Writing to the bucket failed: " + se.Error()
	}
	var be *bucketError
	if errors.As(err, &be) {
		return "Writing to the bucket failed: " + be.Error()
	}
	return "Reading the data to export failed on the MeteorCloud side. It is retried automatically."
}

// bucketError marks an error reaching the bucket (network, refused address).
type bucketError struct{ err error }

func (e *bucketError) Error() string { return e.err.Error() }
func (e *bucketError) Unwrap() error { return e.err }

// ManifestFile is one data file in a manifest.
type ManifestFile struct {
	Key           string `json:"key"`
	ApplicationID string `json:"application_id"`
	Application   string `json:"application"`
	Stream        string `json:"stream"`
	Rows          int64  `json:"rows"`
	Bytes         int64  `json:"bytes"`
}

// Manifest is written after a window's data files: loaders wait for it.
type Manifest struct {
	FormatVersion  int            `json:"format_version"`
	Schema         string         `json:"schema"`
	Columns        []string       `json:"columns"`
	ExportID       string         `json:"export_id"`
	OrganizationID string         `json:"organization_id"`
	Schedule       string         `json:"schedule"`
	WindowStart    time.Time      `json:"window_start"`
	WindowEnd      time.Time      `json:"window_end"`
	Rows           int64          `json:"rows"`
	Bytes          int64          `json:"bytes"`
	Files          []ManifestFile `json:"files"`
	WrittenAt      time.Time      `json:"written_at"`
}

func (r *Runner) exportWindow(ctx context.Context, e *Export, bucket Bucket, w Window) (*Manifest, error) {
	sel := storage.ExportWindow{OrganizationID: e.OrganizationID, ApplicationIDs: e.ApplicationIDs, Start: w.Start, End: w.End}
	groups, err := r.Source.ExportGroups(ctx, sel)
	if err != nil {
		return nil, fmt.Errorf("list window: %w", err)
	}
	m := &Manifest{FormatVersion: 1, Schema: "meteorcloud.app_events.v1", Columns: storage.ExportColumns,
		ExportID: e.ID, OrganizationID: e.OrganizationID, Schedule: e.Schedule, WindowStart: w.Start, WindowEnd: w.End,
		Files: []ManifestFile{}}
	per := r.Cfg.RowsPerFile
	if per <= 0 {
		per = 1_000_000
	}
	for _, g := range groups {
		if len(e.Streams) > 0 && !streams.MatchAny(e.Streams, g.Stream) {
			continue
		}
		for n, offset := 0, int64(0); offset < g.Rows; n, offset = n+1, offset+per {
			key := bucket.Key(DataKey(e, w, g.ApplicationID, g.Stream, n))
			var written int64
			err := r.Source.ExportParquet(ctx, sel, g.ApplicationID, g.Stream, offset, per, r.Cfg.QueryTimeout,
				func(body io.Reader) error {
					var uerr error
					written, uerr = bucket.Upload(ctx, key, body, ParquetContentType)
					if uerr != nil {
						return &bucketError{err: uerr}
					}
					return nil
				})
			if err != nil {
				return nil, err
			}
			rows := min(per, g.Rows-offset)
			m.Files = append(m.Files, ManifestFile{Key: key, ApplicationID: g.ApplicationID, Application: g.Application,
				Stream: g.Stream, Rows: rows, Bytes: written})
			m.Rows += rows
			m.Bytes += written
		}
	}
	m.WrittenAt = r.Now().UTC()
	data, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return nil, err
	}
	if err := bucket.PutObject(ctx, bucket.Key(ManifestKey(e, w)), data, "application/json"); err != nil {
		return nil, &bucketError{err: err}
	}
	return m, nil
}

func (r *Runner) updateLag(exports []Export) {
	r.mu.Lock()
	defer r.mu.Unlock()
	now := r.Now().UTC()
	var worst time.Duration
	for _, e := range exports {
		if st := r.state[e.ID]; st != nil {
			if lag := now.Sub(st.until); lag > worst {
				worst = lag
			}
		}
	}
	r.Metrics.maxLag.Set(worst.Seconds())
}
