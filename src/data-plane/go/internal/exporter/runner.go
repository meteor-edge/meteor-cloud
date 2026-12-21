package exporter

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"slices"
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
	ExportFile(ctx context.Context, w storage.ExportWindow, shape storage.ExportShape, applicationID, stream string,
		offset, limit int64, timeout time.Duration, fn func(io.Reader) error) error
	// SetExportHold tells retention to keep app events received from until on (nil: no hold).
	SetExportHold(ctx context.Context, until *time.Time) error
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
	Progress(ctx context.Context, exportID string, generation int64, until time.Time, rows, bytes, files int64) error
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
	// RetentionDays is how long app events are kept (DATAPLANE_RETENTION_APP_DAYS, 0: forever).
	// Windows older than that are still written, but their manifest says they may be incomplete.
	RetentionDays int
	// RecheckEvery is how often, at most, a running export re-reads the snapshot between
	// windows, so a pause, delete or change stops it after the current window (default 5s).
	RecheckEvery time.Duration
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

	snapMu  sync.Mutex // serializes snapshot reads (the client keeps the ETag)
	snap    *Snapshot
	snapAt  time.Time
	snapErr error
}

type exportState struct {
	until    time.Time // everything received before this is exported (local, may be ahead of the snapshot)
	gen      int64     // the export's generation the local watermark belongs to
	schedule string    // a schedule change starts again from the control plane's watermark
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
	snap, err := r.snapshot(ctx, 0)
	if err != nil || snap == nil {
		// No new windows while the control plane can't be asked: a pause, delete or
		// edit made meanwhile must not be missed.
		return
	}
	exports := append([]Export(nil), snap.Exports...)
	sort.Slice(exports, func(i, j int) bool { return exports[i].ID < exports[j].ID })
	r.forget(exports)
	r.Metrics.running.Set(float64(len(exports)))
	r.setHold(ctx, exports, snap.Holds)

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
	// The hold comes from a fresh snapshot: a re-export or edit made during the pass
	// moved the watermark back (and the control plane ignored the old generation's
	// reports). Without a fresh read the hold set at the start of the pass stays.
	if fresh, err := r.snapshot(ctx, 0); err == nil && fresh != nil {
		r.setHold(ctx, fresh.Exports, fresh.Holds)
	}
}

// setHold records the oldest data a running export has not written, so the
// retention job keeps it (up to its grace period). A failed write only delays
// the hold's update; the next pass writes it again.
func (r *Runner) setHold(ctx context.Context, exports []Export, holds []Hold) {
	var hold *time.Time
	for _, h := range holds {
		if since := h.Since.UTC(); hold == nil || since.Before(*hold) {
			hold = &since
		}
	}
	for i := range exports {
		st := r.stateOf(&exports[i])
		r.mu.Lock()
		until := st.until
		r.mu.Unlock()
		if hold == nil || until.Before(*hold) {
			hold = &until
		}
	}
	if err := r.Source.SetExportHold(ctx, hold); err != nil && ctx.Err() == nil {
		r.Log.Warn("export hold", "error", err.Error())
	}
}

// snapshot returns the control plane's snapshot, read again when the last read is
// older than maxAge. On a failed read it returns the last good one with the error.
func (r *Runner) snapshot(ctx context.Context, maxAge time.Duration) (*Snapshot, error) {
	r.snapMu.Lock()
	defer r.snapMu.Unlock()
	now := r.Now()
	if r.snap != nil && maxAge > 0 && now.Sub(r.snapAt) < maxAge {
		return r.snap, r.snapErr
	}
	snap, err := r.Reporter.Snapshot(ctx)
	r.snapAt, r.snapErr = now, err
	if err != nil {
		r.Log.Warn("export snapshot", "error", err.Error())
		r.Metrics.snapshotErrors.Inc()
		return r.snap, err
	}
	r.snap = snap
	return snap, nil
}

// current reports whether e still runs unchanged: paused, deleted or edited
// exports stop after the window in progress.
func (r *Runner) current(ctx context.Context, e *Export) bool {
	every := r.Cfg.RecheckEvery
	if every <= 0 {
		every = 5 * time.Second
	}
	snap, err := r.snapshot(ctx, every)
	if err != nil || snap == nil {
		return false // control plane unreachable: stop, the next pass asks again
	}
	for i := range snap.Exports {
		if snap.Exports[i].ID == e.ID {
			return sameDefinition(&snap.Exports[i], e)
		}
	}
	return false
}

// Shape is which columns the export writes.
func (e *Export) Shape() storage.ExportShape {
	return storage.ExportShape{Fields: e.Columns, OmitData: e.IncludeData != nil && !*e.IncludeData, HashSalt: e.HashSalt,
		Format: e.FileFormat()}
}

func sameDefinition(a, b *Export) bool {
	return a.OrganizationID == b.OrganizationID && a.DestinationID == b.DestinationID &&
		a.Schedule == b.Schedule && a.StartAt.Equal(b.StartAt) && a.Destination == b.Destination && a.Generation == b.Generation &&
		slices.Equal(a.ApplicationIDs, b.ApplicationIDs) && slices.Equal(a.Streams, b.Streams) &&
		slices.Equal(a.Columns, b.Columns) && a.Shape().OmitData == b.Shape().OmitData && a.HashSalt == b.HashSalt &&
		a.FileFormat() == b.FileFormat()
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
	if st == nil || st.schedule != e.Schedule {
		st = &exportState{schedule: e.Schedule}
		r.state[e.ID] = st
	}
	from := Floor(e.StartAt, e.Schedule)
	if e.ExportedUntil != nil && e.ExportedUntil.After(from) {
		from = e.ExportedUntil.UTC()
	}
	if st.gen != e.Generation {
		// Re-export: the control plane moved the watermark back on purpose.
		*st = exportState{until: from, gen: e.Generation, schedule: e.Schedule}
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
		r.fail(ctx, e, st, err)
		return
	}
	for _, w := range windows {
		if ctx.Err() != nil {
			return
		}
		// Also before the first window: the export may have waited for a free slot.
		if !r.current(ctx, e) {
			r.Log.Info("export changed or stopped, ending its pass", "export_id", e.ID)
			return
		}
		res, err := r.exportWindow(ctx, e, bucket, w)
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			r.Metrics.windows.WithLabelValues("failed").Inc()
			r.fail(ctx, e, st, err)
			return
		}
		// The watermark moves only once the control plane has the report: a lost report
		// means the window is written again later (same names) and reported again.
		if err := r.Reporter.Progress(ctx, e.ID, e.Generation, w.End, res.Rows, res.Bytes, int64(len(res.Files))); err != nil {
			if errors.Is(err, ErrExportGone) {
				r.mu.Lock()
				delete(r.state, e.ID)
				r.mu.Unlock()
				return
			}
			r.Log.Warn("export progress report", "export_id", e.ID, "error", err.Error())
			r.fail(ctx, e, st, fmt.Errorf("progress report: %w", err))
			return
		}
		r.mu.Lock()
		st.until, st.failures, st.retryAt = w.End, 0, time.Time{}
		r.mu.Unlock()
		// Counted once the window is accepted (a window written again is not counted twice).
		if res.Complete {
			r.Metrics.windows.WithLabelValues("written").Inc()
		} else {
			r.Metrics.windows.WithLabelValues("incomplete").Inc()
			r.Log.Warn("export window older than app retention, rows may be missing", "export_id", e.ID,
				"organization_id", e.OrganizationID, "window_start", w.Start, "retention_days", r.Cfg.RetentionDays)
		}
		r.Metrics.rows.Add(float64(res.Rows))
		r.Metrics.bytes.Add(float64(res.Bytes))
		r.Metrics.files.Add(float64(len(res.Files)))
		r.Log.Info("export window written", "export_id", e.ID, "organization_id", e.OrganizationID,
			"window_start", w.Start, "window_end", w.End, "rows", res.Rows, "files", len(res.Files))
	}
}

func (r *Runner) fail(ctx context.Context, e *Export, st *exportState, err error) {
	now := r.Now().UTC() // the backoff starts now, not when the pass started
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

// BucketError marks err as being about the customer's bucket settings, so users see it.
func BucketError(err error) error { return &bucketError{err: err} }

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
	FormatVersion int      `json:"format_version"`
	FileFormat    string   `json:"file_format"` // parquet | csv (gzipped)
	Schema        string   `json:"schema"`
	Columns       []string `json:"columns"`
	// Fields says where each data_<name> column comes from (and whether it is hashed).
	Fields         []storage.ExportField `json:"fields,omitempty"`
	ExportID       string                `json:"export_id"`
	OrganizationID string                `json:"organization_id"`
	Schedule       string                `json:"schedule"`
	WindowStart    time.Time             `json:"window_start"`
	WindowEnd      time.Time             `json:"window_end"`
	Rows           int64                 `json:"rows"`
	Bytes          int64                 `json:"bytes"`
	Files          []ManifestFile        `json:"files"`
	// Complete is false when the window is older than the app retention period
	// when it was written: rows may have been deleted before they were exported.
	Complete  bool      `json:"complete"`
	WrittenAt time.Time `json:"written_at"`
}

// errWindowChanged: rows arrived in a window while it was written (page
// boundaries may have moved). Retried; the same file names are overwritten.
var errWindowChanged = errors.New("window received rows while it was exported")

func (r *Runner) exportWindow(ctx context.Context, e *Export, bucket Bucket, w Window) (*Manifest, error) {
	sel := storage.ExportWindow{OrganizationID: e.OrganizationID, ApplicationIDs: e.ApplicationIDs, Start: w.Start, End: w.End}
	groups, err := r.Source.ExportGroups(ctx, sel)
	if err != nil {
		return nil, fmt.Errorf("list window: %w", err)
	}
	shape := e.Shape()
	m := &Manifest{FormatVersion: 1, FileFormat: shape.Format, Schema: "meteorcloud.app_events.v1", Columns: shape.Columns(), Fields: e.Columns,
		ExportID: e.ID, OrganizationID: e.OrganizationID, Schedule: e.Schedule, WindowStart: w.Start, WindowEnd: w.End,
		Files: []ManifestFile{}, Complete: true}
	if days := r.Cfg.RetentionDays; days > 0 && w.Start.Before(r.Now().UTC().Add(-time.Duration(days)*24*time.Hour)) {
		m.Complete = false
	}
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
			err := r.Source.ExportFile(ctx, sel, shape, g.ApplicationID, g.Stream, offset, per, r.Cfg.QueryTimeout,
				func(body io.Reader) error {
					var uerr error
					written, uerr = bucket.Upload(ctx, key, body, ContentType(shape.Format))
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
	// Count again: a row inserted meanwhile shifts the pages (LIMIT/OFFSET), so a
	// changed count means files may hold a row twice or miss one. Write it again.
	again, err := r.Source.ExportGroups(ctx, sel)
	if err != nil {
		return nil, fmt.Errorf("list window: %w", err)
	}
	if !sameCounts(groups, again) {
		return nil, errWindowChanged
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
			// The next window is due once it ended and closed; overdue is the wait past that
			// (a daily export is not "behind" at noon). A re-export counts until caught up.
			due := Floor(st.until, e.Schedule).Add(Length(e.Schedule)).Add(r.Cfg.CloseDelay)
			if lag := now.Sub(due); lag > worst {
				worst = lag
			}
		}
	}
	r.Metrics.maxLag.Set(worst.Seconds())
}

func sameCounts(a, b []storage.ExportGroup) bool {
	return slices.EqualFunc(a, b, func(x, y storage.ExportGroup) bool {
		return x.ApplicationID == y.ApplicationID && x.Stream == y.Stream && x.Rows == y.Rows
	})
}
