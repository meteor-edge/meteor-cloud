package exporter

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"

	"meteorcloud/dataplane/internal/objstore"
	"meteorcloud/dataplane/internal/storage"
)

var t0 = time.Date(2026, 12, 21, 8, 0, 0, 0, time.UTC)

type fakeSource struct {
	mu      sync.Mutex
	groups  []storage.ExportGroup
	queries []string
	fail    error
	grow    bool // every listing finds one row more (rows arriving during the export)
	holds   []string
	formats []string // shape format of every data file query
}

func (s *fakeSource) ExportGroups(_ context.Context, w storage.ExportWindow) ([]storage.ExportGroup, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.queries = append(s.queries, fmt.Sprintf("groups %s %s-%s %v", w.OrganizationID, w.Start.Format("15"), w.End.Format("15"), w.ApplicationIDs))
	if s.fail != nil {
		return nil, s.fail
	}
	if s.grow {
		out := append([]storage.ExportGroup(nil), s.groups...)
		s.groups[0].Rows++
		return out, nil
	}
	return s.groups, nil
}

func (s *fakeSource) ExportFile(_ context.Context, w storage.ExportWindow, shape storage.ExportShape, app, stream string, offset, limit int64,
	_ time.Duration, fn func(io.Reader) error) error {
	s.mu.Lock()
	s.formats = append(s.formats, shape.Format)
	s.queries = append(s.queries, fmt.Sprintf("parquet %s %s %d+%d", app, stream, offset, limit))
	s.mu.Unlock()
	return fn(strings.NewReader(fmt.Sprintf("PAR1 %s %s %d", app, stream, offset)))
}

func (s *fakeSource) SetExportHold(_ context.Context, until *time.Time) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if until == nil {
		s.holds = append(s.holds, "none")
	} else {
		s.holds = append(s.holds, until.Format("01-02T15"))
	}
	return nil
}

type fakeBucket struct {
	mu      sync.Mutex
	objects map[string][]byte
	types   map[string]string // content type of uploaded data files
	order   []string
	fail    error
}

func (b *fakeBucket) Key(rel string) string { return "lake/" + rel }
func (b *fakeBucket) Upload(_ context.Context, key string, r io.Reader, contentType string) (int64, error) {
	data, _ := io.ReadAll(r)
	b.mu.Lock()
	if b.types == nil {
		b.types = map[string]string{}
	}
	b.types[key] = contentType
	b.mu.Unlock()
	return int64(len(data)), b.PutObject(context.Background(), key, data, "")
}
func (b *fakeBucket) PutObject(_ context.Context, key string, body []byte, _ string) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.fail != nil {
		return b.fail
	}
	b.objects[key] = body
	b.order = append(b.order, key)
	return nil
}

type fakeReporter struct {
	mu       sync.Mutex
	snap     *Snapshot
	progress []string
	failures []string
	snaps    int
	snapErr  error // Snapshot answers this error
	progErr  error // Progress answers this error (the report is not recorded)
	// onProgress runs after each progress report (with the lock held).
	onProgress func(r *fakeReporter)
}

func (r *fakeReporter) Snapshot(context.Context) (*Snapshot, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.snaps++
	if r.snapErr != nil {
		return nil, r.snapErr
	}
	return r.snap, nil
}
func (r *fakeReporter) Progress(_ context.Context, id string, _ int64, until time.Time, rows, _, files int64) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.progErr != nil {
		return r.progErr
	}
	if r.onProgress != nil {
		defer r.onProgress(r)
	}
	r.progress = append(r.progress, fmt.Sprintf("%s %s rows=%d files=%d", id, until.Format("15:04"), rows, files))
	return nil
}
func (r *fakeReporter) Failure(_ context.Context, id, msg string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.failures = append(r.failures, id+" "+msg)
	return nil
}

func setup(now time.Time, exports ...Export) (*Runner, *fakeSource, *fakeBucket, *fakeReporter) {
	src := &fakeSource{}
	bucket := &fakeBucket{objects: map[string][]byte{}}
	rep := &fakeReporter{snap: &Snapshot{Exports: exports}}
	clock := now
	r := &Runner{
		Cfg:       Config{CloseDelay: 15 * time.Minute, Concurrency: 2, MaxWindowsPerPass: 24, RowsPerFile: 100, RetryMin: time.Minute, RetryMax: time.Hour},
		Source:    src,
		Reporter:  rep,
		NewBucket: func(Destination) (Bucket, error) { return bucket, nil },
		Metrics:   NewMetrics(prometheus.NewRegistry()),
		Log:       slog.New(slog.NewTextHandler(io.Discard, nil)),
		Now:       func() time.Time { return clock },
	}
	return r, src, bucket, rep
}

func export(id string, start time.Time) Export {
	return Export{ID: id, OrganizationID: "org-1", Schedule: "hourly", State: "active", StartAt: start}
}

func TestCSVExportsWriteGzippedCSVFiles(t *testing.T) {
	e := export("exp-00000001", t0)
	e.Format = "csv"
	r, src, bucket, _ := setup(t0.Add(75*time.Minute), e)
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Application: "a", Stream: "s", Rows: 2}}
	r.Pass(context.Background())
	var manifest Manifest
	var data []string
	for _, key := range bucket.order {
		if strings.HasSuffix(key, "manifest.json") {
			if err := json.Unmarshal(bucket.objects[key], &manifest); err != nil {
				t.Fatal(err)
			}
			continue
		}
		data = append(data, key)
		if bucket.types[key] != "application/gzip" {
			t.Fatalf("%s content type %q", key, bucket.types[key])
		}
	}
	if len(data) != 1 || !strings.HasSuffix(data[0], "-000.csv.gz") {
		t.Fatalf("data files %v", data)
	}
	if manifest.FileFormat != "csv" || len(manifest.Files) != 1 || manifest.Files[0].Key != data[0] {
		t.Fatalf("manifest %+v", manifest)
	}
	if fmt.Sprint(src.formats) != "[csv]" {
		t.Fatalf("formats %v", src.formats)
	}
}

func TestOnlyClosedWindowsAreExported(t *testing.T) {
	// 10:14: the 09:00-10:00 window closes at 10:15, so only 08:00-09:00 is due.
	r, src, bucket, rep := setup(t0.Add(2*time.Hour+14*time.Minute), export("exp-00000001", t0.Add(20*time.Minute)))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Application: "a", Stream: "sensors.temp", Rows: 5}}
	r.Pass(context.Background())
	if len(rep.progress) != 1 || rep.progress[0] != "exp-00000001 09:00 rows=5 files=1" {
		t.Fatalf("progress %v", rep.progress)
	}
	want := []string{
		"lake/meteorcloud/v1/app_events/org=org-1/app=app-a/stream=sensors.temp/dt=2026-12-21/hour=08/part-exp-0000-20261221T08-000.parquet",
		"lake/meteorcloud/v1/_manifests/export=exp-00000001/dt=2026-12-21/hour=08/manifest.json",
	}
	if strings.Join(bucket.order, "\n") != strings.Join(want, "\n") {
		t.Fatalf("written:\n%s", strings.Join(bucket.order, "\n"))
	}
	var m Manifest
	if err := json.Unmarshal(bucket.objects[want[1]], &m); err != nil {
		t.Fatal(err)
	}
	if m.Rows != 5 || len(m.Files) != 1 || !m.WindowStart.Equal(t0) || !m.WindowEnd.Equal(t0.Add(time.Hour)) || m.Columns[0] != "event_id" {
		t.Fatalf("manifest %+v", m)
	}

	// Nothing new is due until 10:15; then the next window, from the local watermark.
	r.Pass(context.Background())
	if len(rep.progress) != 1 {
		t.Fatalf("window written twice: %v", rep.progress)
	}
	r.Now = func() time.Time { return t0.Add(2*time.Hour + 15*time.Minute) }
	r.Pass(context.Background())
	if len(rep.progress) != 2 || rep.progress[1] != "exp-00000001 10:00 rows=5 files=1" {
		t.Fatalf("progress %v", rep.progress)
	}
}

func TestBackfillStartsAtTheWatermarkAndIsBounded(t *testing.T) {
	e := export("exp-1", t0.Add(-48*time.Hour))
	until := t0.Add(-30 * time.Hour)
	e.ExportedUntil = &until
	r, _, _, rep := setup(t0, e)
	r.Cfg.MaxWindowsPerPass = 3
	r.Pass(context.Background())
	if len(rep.progress) != 3 || !strings.HasPrefix(rep.progress[0], "exp-1 03:00") {
		t.Fatalf("progress %v", rep.progress)
	}
}

func TestEmptyWindowWritesOnlyTheManifest(t *testing.T) {
	r, _, bucket, rep := setup(t0.Add(2*time.Hour), export("exp-1", t0))
	r.Pass(context.Background())
	if len(bucket.order) != 1 || !strings.HasSuffix(bucket.order[0], "manifest.json") || rep.progress[0] != "exp-1 09:00 rows=0 files=0" {
		t.Fatalf("written %v progress %v", bucket.order, rep.progress)
	}
}

func TestStreamFilterAndFileSplit(t *testing.T) {
	e := export("exp-1", t0)
	e.Streams = []string{"sensors.**"}
	e.ApplicationIDs = []string{"app-a"}
	r, src, bucket, rep := setup(t0.Add(2*time.Hour), e)
	src.groups = []storage.ExportGroup{
		{ApplicationID: "app-a", Stream: "logs.debug", Rows: 7},
		{ApplicationID: "app-a", Stream: "sensors.temp", Rows: 250},
	}
	r.Pass(context.Background())
	var parts []string
	for _, k := range bucket.order {
		if strings.HasSuffix(k, ".parquet") {
			parts = append(parts, k[strings.LastIndex(k, "/")+1:])
		}
	}
	sort.Strings(parts)
	if strings.Join(parts, ",") != "part-exp-1-20261221T08-000.parquet,part-exp-1-20261221T08-001.parquet,part-exp-1-20261221T08-002.parquet" {
		t.Fatalf("parts %v", parts)
	}
	if rep.progress[0] != "exp-1 09:00 rows=250 files=3" {
		t.Fatalf("progress %v", rep.progress)
	}
	if !strings.Contains(src.queries[0], "[app-a]") || !strings.Contains(strings.Join(src.queries, ";"), "parquet app-a sensors.temp 200+100") {
		t.Fatalf("queries %v", src.queries)
	}
}

func TestDailySchedule(t *testing.T) {
	e := export("exp-1", t0)
	e.Schedule = "daily"
	r, _, bucket, rep := setup(time.Date(2026, 12, 22, 0, 14, 0, 0, time.UTC), e)
	r.Pass(context.Background())
	if len(rep.progress) != 0 {
		t.Fatalf("day closed too early: %v", rep.progress)
	}
	r.Now = func() time.Time { return time.Date(2026, 12, 22, 0, 15, 0, 0, time.UTC) }
	r.Pass(context.Background())
	if len(rep.progress) != 1 || rep.progress[0] != "exp-1 00:00 rows=0 files=0" ||
		bucket.order[0] != "lake/meteorcloud/v1/_manifests/export=exp-1/dt=2026-12-21/manifest.json" {
		t.Fatalf("progress %v written %v", rep.progress, bucket.order)
	}
}

func TestFailuresAreReportedSafelyAndBackedOff(t *testing.T) {
	now := t0.Add(5 * time.Hour)
	r, src, bucket, rep := setup(now, export("exp-1", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	bucket.fail = &objstore.Error{Op: "put", Status: 403, Code: "AccessDenied"}
	r.Pass(context.Background())
	if len(rep.failures) != 1 || rep.failures[0] != "exp-1 Writing to the bucket failed: put: AccessDenied (HTTP 403)" {
		t.Fatalf("failures %v", rep.failures)
	}
	r.Pass(context.Background()) // within the backoff: not tried again
	if len(rep.failures) != 1 {
		t.Fatalf("retried during backoff: %v", rep.failures)
	}
	bucket.fail = nil
	r.Now = func() time.Time { return now.Add(time.Minute) }
	r.Pass(context.Background())
	if len(rep.progress) != 4 {
		t.Fatalf("after recovery: %v", rep.progress)
	}

	// Internal errors never reach users as they are.
	r2, src2, _, rep2 := setup(now, export("exp-2", t0))
	src2.fail = errors.New("clickhouse: status 500: Code: 241. DB::Exception: Memory limit exceeded on host ch-0")
	r2.Pass(context.Background())
	if len(rep2.failures) != 1 || strings.Contains(rep2.failures[0], "ch-0") || !strings.Contains(rep2.failures[0], "MeteorCloud side") {
		t.Fatalf("failures %v", rep2.failures)
	}
}

func TestPausedExportIsForgotten(t *testing.T) {
	r, _, _, rep := setup(t0.Add(2*time.Hour), export("exp-1", t0))
	r.Pass(context.Background())
	rep.snap = &Snapshot{}
	r.Pass(context.Background())
	if len(r.state) != 0 {
		t.Fatalf("state kept for a paused export: %v", r.state)
	}
}

type fakeChecker struct{ err error }

func (c fakeChecker) Check(context.Context) error { return c.err }

func TestTestHandler(t *testing.T) {
	var checkErr error
	h := &TestHandler{Token: "tok", Metrics: NewMetrics(prometheus.NewRegistry()),
		NewBucket: func(d Destination) (Checker, error) {
			if d.Bucket != "lake" {
				return nil, errors.New("unexpected destination")
			}
			return fakeChecker{err: checkErr}, nil
		}}
	srv := httptest.NewServer(h)
	defer srv.Close()
	post := func(token string) (int, map[string]any) {
		req, _ := http.NewRequest(http.MethodPost, srv.URL, bytes.NewReader([]byte(`{"organization_id":"o","destination":{"bucket":"lake"}}`)))
		req.Header.Set(TokenHeader, token)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		var out map[string]any
		json.NewDecoder(resp.Body).Decode(&out)
		return resp.StatusCode, out
	}
	if code, _ := post("wrong"); code != 401 {
		t.Fatalf("wrong token: %d", code)
	}
	if code, out := post("tok"); code != 200 || out["ok"] != true {
		t.Fatalf("ok: %d %v", code, out)
	}
	checkErr = &objstore.Error{Op: "put", Status: 404, Code: "NoSuchBucket"}
	if _, out := post("tok"); out["ok"] != false || out["error"] != "put: NoSuchBucket (HTTP 404)" {
		t.Fatalf("failed: %v", out)
	}
}

func TestControlPlaneClient(t *testing.T) {
	var got []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get(TokenHeader) != "tok" {
			w.WriteHeader(401)
			return
		}
		got = append(got, r.Method+" "+r.URL.Path+" "+r.Header.Get("If-None-Match"))
		if r.URL.Path == "/internal/exports/e1/progress" {
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			if body["generation"] != float64(2) || body["rows"] != float64(1) {
				t.Errorf("progress body %v", body)
			}
		}
		switch {
		case r.URL.Path == "/internal/exports/snapshot" && r.Header.Get("If-None-Match") == `"v1"`:
			w.WriteHeader(304)
		case r.URL.Path == "/internal/exports/snapshot":
			w.Header().Set("ETag", `"v1"`)
			fmt.Fprint(w, `{"version":"v1","exports":[{"id":"e1","organization_id":"o","schedule":"hourly","state":"active",
				"start_at":"2026-12-21T08:00:00Z","exported_until":null,"destination":{"bucket":"lake"}}]}`)
		case strings.HasSuffix(r.URL.Path, "/gone/progress"):
			w.WriteHeader(404)
		default:
			w.WriteHeader(204)
		}
	}))
	defer srv.Close()
	cp := &ControlPlane{BaseURL: srv.URL, Token: "tok"}
	s1, err := cp.Snapshot(context.Background())
	if err != nil || len(s1.Exports) != 1 || s1.Exports[0].Destination.Bucket != "lake" {
		t.Fatalf("snapshot %+v %v", s1, err)
	}
	s2, err := cp.Snapshot(context.Background())
	if err != nil || s2 != s1 {
		t.Fatalf("304 should keep the snapshot: %v", err)
	}
	if err := cp.Progress(context.Background(), "e1", 2, t0, 1, 2, 3); err != nil {
		t.Fatal(err)
	}
	if err := cp.Progress(context.Background(), "gone", 0, t0, 1, 2, 3); !errors.Is(err, ErrExportGone) {
		t.Fatalf("gone: %v", err)
	}
	if got[1] != `GET /internal/exports/snapshot "v1"` {
		t.Fatalf("requests %v", got)
	}
}

func TestPauseOrChangeStopsAPassAfterTheCurrentWindow(t *testing.T) {
	for name, change := range map[string]func(*fakeReporter){
		"paused": func(r *fakeReporter) { r.snap = &Snapshot{} },
		"key rotated": func(r *fakeReporter) {
			e := r.snap.Exports[0]
			e.Destination.SecretAccessKey = "new"
			r.snap = &Snapshot{Exports: []Export{e}}
		},
	} {
		t.Run(name, func(t *testing.T) {
			r, src, _, rep := setup(t0.Add(6*time.Hour), export("exp-00000001", t0))
			var clockMu sync.Mutex
			clock := t0.Add(6 * time.Hour)
			r.Now = func() time.Time { // a minute per call: every re-check reads the snapshot again
				clockMu.Lock()
				defer clockMu.Unlock()
				clock = clock.Add(time.Minute)
				return clock
			}
			src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
			rep.onProgress = change
			r.Pass(context.Background())
			if len(rep.progress) != 1 {
				t.Fatalf("windows written after the change: %v", rep.progress)
			}
		})
	}
	// Unchanged: the whole backlog in one pass, and the snapshot is not re-read for
	// every window (once at the start, once for the final hold).
	r, src, _, rep := setup(t0.Add(6*time.Hour), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	if len(rep.progress) != 5 || rep.snaps != 2 {
		t.Fatalf("progress %v, snapshot reads %d", rep.progress, rep.snaps)
	}
}

func TestRowsArrivingDuringTheExportRetryTheWindow(t *testing.T) {
	r, src, bucket, rep := setup(t0.Add(75*time.Minute), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 150}}
	src.grow = true
	r.Pass(context.Background())
	if len(rep.progress) != 0 || len(rep.failures) != 1 {
		t.Fatalf("progress %v failures %v", rep.progress, rep.failures)
	}
	for key := range bucket.objects {
		if strings.HasSuffix(key, "manifest.json") {
			t.Fatalf("manifest written for a changed window: %s", key)
		}
	}
}

func TestWindowsOlderThanRetentionAreMarkedIncomplete(t *testing.T) {
	now := t0.Add(10 * 24 * time.Hour)
	r, src, bucket, _ := setup(now, export("exp-00000001", now.Add(-7*24*time.Hour-2*time.Hour)))
	r.Cfg.RetentionDays = 7
	r.Cfg.MaxWindowsPerPass = 3
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	var complete []bool
	for _, key := range bucket.order {
		if strings.HasSuffix(key, "manifest.json") {
			var m Manifest
			if err := json.Unmarshal(bucket.objects[key], &m); err != nil {
				t.Fatal(err)
			}
			complete = append(complete, m.Complete)
		}
	}
	if fmt.Sprint(complete) != "[false false true]" {
		t.Fatalf("complete flags %v", complete)
	}
}

func TestHoldIsTheOldestUnexportedPoint(t *testing.T) {
	r, src, _, _ := setup(t0.Add(3*time.Hour), export("exp-00000001", t0), export("exp-00000002", t0.Add(-5*time.Hour)))
	r.Cfg.MaxWindowsPerPass = 1
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	// Before: the older export's start; after: it wrote one window.
	if fmt.Sprint(src.holds) != "[12-21T03 12-21T04]" {
		t.Fatalf("holds %v", src.holds)
	}
	rep := r.Reporter.(*fakeReporter)
	rep.snap = &Snapshot{}
	r.Pass(context.Background())
	if src.holds[len(src.holds)-1] != "none" {
		t.Fatalf("no export runs, hold %v", src.holds)
	}
}

func TestReexportStartsAgainFromTheMovedWatermark(t *testing.T) {
	r, src, _, rep := setup(t0.Add(3*time.Hour), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	if len(rep.progress) != 2 {
		t.Fatalf("progress %v", rep.progress)
	}
	// The control plane moves the watermark back to 08:00 with a new generation.
	e := export("exp-00000001", t0)
	until := t0
	e.ExportedUntil, e.Generation = &until, 1
	rep.snap = &Snapshot{Exports: []Export{e}}
	rep.progress = nil
	r.Pass(context.Background())
	if fmt.Sprint(rep.progress) != "[exp-00000001 09:00 rows=1 files=1 exp-00000001 10:00 rows=1 files=1]" {
		t.Fatalf("after re-export: %v", rep.progress)
	}
}

func TestTheFinalHoldFollowsAReexportMadeDuringThePass(t *testing.T) {
	r, src, _, rep := setup(t0.Add(3*time.Hour), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	// After the first window's report the control plane moves the watermark back
	// to two days ago with a new generation (the old generation's report is ignored).
	rep.onProgress = func(rep *fakeReporter) {
		e := export("exp-00000001", t0.Add(-48*time.Hour))
		until := t0.Add(-48 * time.Hour)
		e.ExportedUntil, e.Generation = &until, 1
		rep.snap = &Snapshot{Exports: []Export{e}}
		rep.onProgress = nil
	}
	r.Pass(context.Background())
	if last := src.holds[len(src.holds)-1]; last != "12-19T08" {
		t.Fatalf("holds %v", src.holds)
	}
}

func TestHoldIncludesExportsTheWorkerCannotRun(t *testing.T) {
	r, src, _, rep := setup(t0.Add(3*time.Hour), export("exp-00000001", t0))
	rep.snap.Holds = []Hold{{ID: "exp-unreadable", Since: t0.Add(-48 * time.Hour)}}
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	if last := src.holds[len(src.holds)-1]; last != "12-19T08" {
		t.Fatalf("holds %v", src.holds)
	}
}

func TestOverdueIsZeroForAHealthyDailyExport(t *testing.T) {
	gauge := func(r *Runner) float64 {
		return testutil.ToFloat64(r.Metrics.maxLag)
	}
	day := time.Date(2026, 12, 21, 0, 0, 0, 0, time.UTC)
	daily := export("exp-00000001", day.Add(-24*time.Hour))
	daily.Schedule = "daily"
	// Noon: yesterday is written, today is not due yet.
	r, src, _, _ := setup(day.Add(12*time.Hour), daily)
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	if got := gauge(r); got != 0 {
		t.Fatalf("healthy daily export overdue %v", got)
	}
	// Nothing written since the start (the bucket fails): the first day closed at
	// 00:15 two days ago, 49 hours before now.
	r, src, bucket, _ := setup(day.Add(48*time.Hour+15*time.Minute+time.Hour), daily)
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	bucket.fail = errors.New("down")
	r.Pass(context.Background())
	if got := gauge(r); got != (49 * time.Hour).Seconds() {
		t.Fatalf("overdue %v", got)
	}
}

func TestManifestListsTypedColumns(t *testing.T) {
	e := export("exp-00000001", t0)
	off := false
	e.Columns = []storage.ExportField{{Name: "email", Path: "user.email", Type: "string", Hash: true}}
	e.IncludeData, e.HashSalt = &off, "salt"
	r, src, bucket, _ := setup(t0.Add(75*time.Minute), e)
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background())
	var m Manifest
	if err := json.Unmarshal(bucket.objects["lake/meteorcloud/v1/_manifests/export=exp-00000001/dt=2026-12-21/hour=08/manifest.json"], &m); err != nil {
		t.Fatal(err)
	}
	cols := strings.Join(m.Columns, ",")
	if strings.Contains(cols, ",data,") || !strings.HasSuffix(cols, ",schema_version,data_email") || len(m.Fields) != 1 || !m.Fields[0].Hash {
		t.Fatalf("manifest columns %s fields %+v", cols, m.Fields)
	}
	if !sameDefinition(&e, &e) {
		t.Fatal("same export differs")
	}
	other := e
	other.Columns = nil
	if sameDefinition(&e, &other) {
		t.Fatal("a column change must stop the pass")
	}
}

func TestNoWindowsWhileTheControlPlaneCannotBeAsked(t *testing.T) {
	r, src, _, rep := setup(t0.Add(3*time.Hour), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 1}}
	r.Pass(context.Background()) // learns the export
	rep.mu.Lock()
	rep.progress, rep.snapErr = nil, errors.New("connection refused")
	rep.mu.Unlock()
	clock := t0.Add(6 * time.Hour)
	r.Now = func() time.Time { return clock }
	r.Pass(context.Background())
	if len(rep.progress) != 0 {
		t.Fatalf("windows written without a fresh snapshot: %v", rep.progress)
	}
}

func TestALostProgressReportWritesTheWindowAgain(t *testing.T) {
	r, src, _, rep := setup(t0.Add(75*time.Minute), export("exp-00000001", t0))
	src.groups = []storage.ExportGroup{{ApplicationID: "app-a", Stream: "s", Rows: 3}}
	rep.progErr = errors.New("502 bad gateway")
	r.Pass(context.Background())
	if len(rep.failures) != 1 {
		t.Fatalf("failures %v", rep.failures)
	}
	rep.mu.Lock()
	rep.progErr = nil
	rep.mu.Unlock()
	clock := t0.Add(75*time.Minute + 2*time.Minute) // after the first backoff
	r.Now = func() time.Time { return clock }
	r.Pass(context.Background())
	if len(rep.progress) != 1 || rep.progress[0] != "exp-00000001 09:00 rows=3 files=1" {
		t.Fatalf("the window was not reported again with its counts: %v", rep.progress)
	}
}

func TestAScheduleChangeStartsFromTheControlPlaneWatermark(t *testing.T) {
	e := export("exp-00000001", t0.Add(-8*time.Hour)) // midnight
	r, src, _, rep := setup(t0.Add(75*time.Minute), e)
	r.Pass(context.Background()) // empty hourly windows up to 09:00
	if got := rep.progress[len(rep.progress)-1]; got != "exp-00000001 09:00 rows=0 files=0" {
		t.Fatalf("last hourly report %s", got)
	}
	// Switched to daily: the control plane moved its watermark back to midnight.
	midnight := t0.Add(-8 * time.Hour)
	daily := e
	daily.Schedule, daily.ExportedUntil = "daily", &midnight
	rep.mu.Lock()
	rep.snap, rep.progress = &Snapshot{Exports: []Export{daily}}, nil
	rep.mu.Unlock()
	clock := t0.Add(17 * time.Hour) // the day is closed
	r.Now = func() time.Time { return clock }
	r.Pass(context.Background())
	last := src.queries[len(src.queries)-1]
	if len(rep.progress) != 1 || !strings.Contains(last, " 00-00 ") {
		t.Fatalf("daily window should cover the whole day: %v, query %q", rep.progress, last)
	}
}
