package osupdate

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/state"
)

// device fakes the helper's os.* operations and the machine they act on.
type device struct {
	engine   string
	booted   string
	pending  bool
	bootID   string
	uptime   float64
	now      time.Time
	calls    []string
	requests []map[string]any
	// installed is what the next reboot boots (an install arms it).
	installed string
	failOp    map[string]error
	health    map[string]string
	persist   error
	downloads int
	dlErr     []error
	removed   []string
}

func (d *device) caps() osengine.Caps {
	if d.engine == osengine.Kairos {
		return osengine.Caps{Sources: []string{osengine.SourceOCI}}
	}
	return osengine.Caps{ExplicitCommit: true, PersistentRollback: true, Sources: []string{osengine.SourceFile}}
}

func (d *device) Call(_ context.Context, op string, params, out any) error {
	d.calls = append(d.calls, op)
	req, _ := params.(map[string]any)
	d.requests = append(d.requests, req)
	if err := d.failOp[op]; err != nil {
		return err
	}
	resp := osengine.Response{OK: true}
	switch op {
	case "os.install":
		if ref, _ := req["oci_ref"].(string); ref == "registry.example/acme/os@sha256:"+strings.Repeat("0", 64) {
			d.installed = "os-1" // the previous image, re-installed
		} else {
			d.installed = "os-2"
		}
		d.pending = d.engine == osengine.Mender
	case "os.commit":
		d.pending = false
	case "os.rollback":
		d.installed = ""
		d.pending = false
	}
	st := osengine.State{Engine: d.engine, Booted: d.booted, Pending: d.pending, Caps: d.caps()}
	resp.State = &st
	b, _ := json.Marshal(resp)
	return json.Unmarshal(b, out)
}

// reboot boots what is armed: the installed OS once, or the old one back.
func (d *device) reboot() {
	d.bootID = fmt.Sprintf("boot-%d", len(d.calls)+int(d.uptime)+1)
	d.uptime = 30
	switch {
	case d.installed != "" && (d.pending || d.engine == osengine.Kairos):
		d.booted = d.installed
	case d.pending:
		d.pending = false // an uncommitted trial: the bootloader returns
	}
	d.installed = ""
}

func newManager(t *testing.T, d *device) *Manager {
	t.Helper()
	st, err := state.NewStore(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if d.bootID == "" {
		d.bootID = "boot-0"
	}
	if d.now.IsZero() {
		d.now = time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)
	}
	return &Manager{Deps: Deps{
		Helper: d, Store: st, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		Download: func(context.Context, string, string) error {
			d.downloads++
			if len(d.dlErr) > 0 {
				err := d.dlErr[0]
				d.dlErr = d.dlErr[1:]
				return err
			}
			return nil
		},
		RemoveArtifact: func(id string) { d.removed = append(d.removed, id) },
		PullCredential: func(context.Context) (string, string, error) { return "device", "pw", nil },
		Health: func(context.Context) map[string]string {
			out := map[string]string{}
			for k, v := range d.health {
				out[k] = v
			}
			return out
		},
		Persistence: func() error { return d.persist },
		BootID:      func() string { return d.bootID },
		Uptime:      func() float64 { return d.uptime },
		Now:         func() time.Time { return d.now },
	}}
}

func menderTarget() Target {
	return Target{ReleaseID: "rel-2", Version: "2.0", Revision: 7, ArtifactID: "art-2", SHA256: strings.Repeat("a", 64),
		Spec: Spec{Engine: osengine.Mender, ArtifactName: "os-2", CommitTimeout: 600}}
}

func TestMenderUpdateCommits(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()

	res := m.Handle(ctx, menderTarget())
	if res.Status != StatusUpdating || res.Phase != PhaseRebooting || !res.Reboot || d.downloads != 1 {
		t.Fatalf("first cycle = %+v (downloads %d)", res, d.downloads)
	}
	if i := slices.Index(d.calls, "os.install"); i < 0 || d.requests[i]["artifact_id"] != "art-2" || d.requests[i]["sha256"] != strings.Repeat("a", 64) {
		t.Fatalf("install = %v %v", d.calls, d.requests)
	}
	// Before the reboot happens: no new install, no reboot asked again yet.
	if res := m.Handle(ctx, menderTarget()); res.Phase != PhaseRebooting || res.Reboot || strings.Count(strings.Join(d.calls, ","), "os.install") != 1 {
		t.Fatalf("while waiting for the reboot = %+v", res)
	}

	d.reboot()
	res = m.Handle(ctx, menderTarget())
	if res.Status != StatusInSync || !res.Applied || !res.Healthy || d.pending {
		t.Fatalf("after the reboot = %+v (pending %v)", res, d.pending)
	}
	if !slices.Contains(d.calls, "os.commit") || !slices.Equal(d.removed, []string{"art-2"}) {
		t.Errorf("calls %v, removed %v", d.calls, d.removed)
	}
	rec, _ := LoadRecord(m.Store)
	if rec.Phase != PhaseCommitted || rec.From != "os-1" || rec.Target != "os-2" {
		t.Errorf("record = %+v", rec)
	}
	// Later cycles report in_sync without touching the engine's install.
	if res := m.Handle(ctx, menderTarget()); res.Status != StatusInSync || strings.Count(strings.Join(d.calls, ","), "os.install") != 1 {
		t.Errorf("steady state = %+v", res)
	}
	if s, ok := LoadStatus(m.Store); !ok || s.Booted != "os-2" || s.Engine != osengine.Mender {
		t.Errorf("status = %+v", s)
	}
}

func TestAlreadyRunningTheTarget(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-2"}
	m := newManager(t, d)
	res := m.Handle(context.Background(), menderTarget())
	if res.Status != StatusInSync || !res.Applied || slices.Contains(d.calls, "os.install") || d.downloads != 0 {
		t.Errorf("result %+v, calls %v", res, d.calls)
	}
}

func TestRefusals(t *testing.T) {
	ctx := context.Background()
	wrongEngine := menderTarget()
	wrongEngine.Spec.Engine = osengine.Kairos
	noFile := menderTarget()
	noFile.ArtifactID = ""
	badName := menderTarget()
	badName.Spec.ArtifactName = "-bad"
	for name, tc := range map[string]struct {
		target  Target
		pending bool
		want    string
	}{
		"engine":     {wrongEngine, false, "OS engine is mender"},
		"no file":    {noFile, false, "no OS image file"},
		"bad name":   {badName, false, "artifact_name"},
		"uncommited": {menderTarget(), true, "not committed"},
	} {
		d := &device{engine: osengine.Mender, booted: "os-1", pending: tc.pending}
		m := newManager(t, d)
		res := m.Handle(ctx, tc.target)
		if res.Status != StatusFailed || !strings.Contains(res.Error, tc.want) {
			t.Errorf("%s: %+v", name, res)
		}
		// The same revision is not tried again.
		calls := len(d.calls)
		if again := m.Handle(ctx, tc.target); again.Status != StatusFailed || len(d.calls) != calls+1 {
			t.Errorf("%s: retried: %+v %v", name, again, d.calls)
		}
	}
}

func TestBootloaderReturnsToTheOldOS(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	// The new kernel never reaches userspace: U-Boot's boot counter returns to os-1.
	d.installed, d.pending = "", false
	d.reboot()
	res := m.Handle(ctx, menderTarget())
	if res.Status != StatusRolledBack || !strings.Contains(res.Error, "did not boot") {
		t.Fatalf("result = %+v", res)
	}
	if res := m.Handle(ctx, menderTarget()); res.Status != StatusRolledBack || strings.Count(strings.Join(d.calls, ","), "os.install") != 1 {
		t.Errorf("rolled back release retried: %+v", res)
	}
	// A new revision is a new attempt.
	next := menderTarget()
	next.Revision = 8
	if res := m.Handle(ctx, next); res.Phase != PhaseRebooting {
		t.Errorf("new revision = %+v", res)
	}
}

func TestGateFailureRollsBack(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy", "flaky": "unhealthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	d.health = map[string]string{"web": "unhealthy", "flaky": "unhealthy"}

	res := m.Handle(ctx, menderTarget())
	if res.Status != StatusUpdating || res.Phase != PhaseVerifying || !strings.Contains(res.Error, "web") || strings.Contains(res.Error, "flaky") {
		t.Fatalf("inside the budget = %+v", res)
	}
	if slices.Contains(d.calls, "os.commit") {
		t.Fatal("committed an unhealthy OS")
	}
	d.uptime += 601
	res = m.Handle(ctx, menderTarget())
	if res.Phase != PhaseRollingBack || !res.Reboot || !slices.Contains(d.calls, "os.rollback") {
		t.Fatalf("after the budget = %+v, calls %v", res, d.calls)
	}
	d.booted = "os-1" // the rollback reboot returns
	d.bootID, d.uptime = "boot-after-rollback", 20
	res = m.Handle(ctx, menderTarget())
	if res.Status != StatusRolledBack || !strings.Contains(res.Error, "failed its checks") || !strings.Contains(res.Error, "web") {
		t.Errorf("after the rollback = %+v", res)
	}
}

func TestPersistenceBlocksTheCommit(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	d.persist = errors.New("/var/lib/meteorcli is on the root filesystem")
	if res := m.Handle(ctx, menderTarget()); res.Phase != PhaseVerifying || !strings.Contains(res.Error, "root filesystem") {
		t.Fatalf("result = %+v", res)
	}
	d.persist = nil
	if res := m.Handle(ctx, menderTarget()); res.Status != StatusInSync {
		t.Errorf("after the fix = %+v", res)
	}
}

func TestDownloadRetries(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", dlErr: []error{errors.New("connection reset")}}
	m := newManager(t, d)
	ctx := context.Background()
	res := m.Handle(ctx, menderTarget())
	if res.Phase != PhaseDownloading || !strings.Contains(res.Error, "attempt 1") {
		t.Fatalf("first = %+v", res)
	}
	if res := m.Handle(ctx, menderTarget()); res.Phase != PhaseRebooting || d.downloads != 2 {
		t.Fatalf("second = %+v", res)
	}

	d2 := &device{engine: osengine.Mender, booted: "os-1", dlErr: []error{fmt.Errorf("checksum mismatch: %w", ErrPermanent)}}
	m2 := newManager(t, d2)
	if res := m2.Handle(ctx, menderTarget()); res.Status != StatusFailed {
		t.Errorf("permanent = %+v", res)
	}
}

func TestDesiredChangeDuringTheUpdate(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", dlErr: []error{errors.New("slow")}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget()) // downloading
	other := menderTarget()
	other.ReleaseID, other.Revision, other.ArtifactID, other.Spec.ArtifactName = "rel-3", 9, "art-3", "os-3"
	m.Handle(ctx, other)
	if !slices.Equal(d.removed, []string{"art-2"}) {
		t.Errorf("old download not removed: %v", d.removed)
	}
	rec, _ := LoadRecord(m.Store)
	if rec.ReleaseID != "rel-3" {
		t.Errorf("record = %+v", rec)
	}

	// Once the swap began, the new release waits.
	d2 := &device{engine: osengine.Mender, booted: "os-1"}
	m2 := newManager(t, d2)
	m2.Handle(ctx, menderTarget()) // rebooting
	res := m2.Handle(ctx, other)
	rec, _ = LoadRecord(m2.Store)
	if rec.ReleaseID != "rel-2" || !strings.Contains(res.Error, "Finishing the OS update to os-2") {
		t.Errorf("result %+v, record %+v", res, rec)
	}
}

func TestRebootAskedAgain(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.now = d.now.Add(11 * time.Minute)
	if res := m.Handle(ctx, menderTarget()); !res.Reboot {
		t.Errorf("reboot not asked again: %+v", res)
	}
}

func TestWaitsForAnAgentUpdate(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	m.AgentUpdatePending = func() bool { return true }
	if res := m.Handle(context.Background(), menderTarget()); res.Status != StatusUpdating || d.downloads != 0 {
		t.Errorf("result = %+v", res)
	}
}

func kairosTarget() Target {
	prev := Spec{Engine: osengine.Kairos, ArtifactName: "os-1", Image: "registry.example/acme/os:1.0", ImageDigest: "sha256:" + strings.Repeat("0", 64)}
	return Target{ReleaseID: "rel-k", Version: "2.0", Revision: 3,
		Spec:     Spec{Engine: osengine.Kairos, ArtifactName: "os-2", CommitTimeout: 300, Image: "registry.example/acme/os:2.0", ImageDigest: "sha256:" + strings.Repeat("e", 64)},
		Previous: &prev}
}

func TestKairosUpdate(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	res := m.Handle(ctx, kairosTarget())
	if !res.Reboot || d.downloads != 0 {
		t.Fatalf("first = %+v, downloads %d", res, d.downloads)
	}
	i := slices.Index(d.calls, "os.install")
	if d.requests[i]["oci_ref"] != "registry.example/acme/os@sha256:"+strings.Repeat("e", 64) || d.requests[i]["password"] != "pw" {
		t.Fatalf("install request = %v", d.requests[i])
	}
	d.reboot()
	res = m.Handle(ctx, kairosTarget())
	if res.Status != StatusInSync || slices.Contains(d.calls, "os.commit") {
		t.Errorf("after the reboot = %+v, calls %v", res, d.calls)
	}
}

func TestKairosRollbackIsMadePermanent(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, kairosTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	if res := m.Handle(ctx, kairosTarget()); res.Phase != PhaseVerifying {
		t.Fatalf("verifying = %+v", res)
	}
	d.uptime += 301
	if res := m.Handle(ctx, kairosTarget()); res.Phase != PhaseRollingBack || !slices.Contains(d.calls, "os.rollback") {
		t.Fatalf("rollback = %+v", res)
	}
	d.booted, d.bootID = "os-1", "fallback-boot" // the fallback entry, for one boot
	res := m.Handle(ctx, kairosTarget())
	if res.Status != StatusRolledBack {
		t.Fatalf("result = %+v", res)
	}
	last := d.requests[len(d.requests)-1]
	if d.calls[len(d.calls)-1] != "os.install" || last["oci_ref"] != "registry.example/acme/os@sha256:"+strings.Repeat("0", 64) {
		t.Errorf("previous image not re-installed: %v %v", d.calls, last)
	}

	// Without a known previous image the report says the rollback is temporary.
	d2 := &device{engine: osengine.Kairos, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m2 := newManager(t, d2)
	tgt := kairosTarget()
	tgt.Previous = nil
	m2.Handle(ctx, tgt)
	d2.installed = ""
	d2.reboot()
	if res := m2.Handle(ctx, tgt); res.Status != StatusRolledBack || !strings.Contains(res.Error, "until the next reboot") {
		t.Errorf("no previous = %+v", res)
	}
}

func TestBusy(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	if Busy(st) {
		t.Error("idle is busy")
	}
	for phase, want := range map[Phase]bool{PhaseDownloading: false, PhaseInstalling: true, PhaseRebooting: true,
		PhaseVerifying: true, PhaseRollingBack: true, PhaseCommitted: false, PhaseFailed: false} {
		_ = SaveRecord(st, Record{Phase: phase})
		if Busy(st) != want {
			t.Errorf("%s: busy = %v", phase, !want)
		}
	}
}

func TestSpec(t *testing.T) {
	s := SpecFrom(map[string]any{"engine": "kairos", "artifact_name": "os-2", "commit_timeout_seconds": float64(120),
		"image": "registry.example:5000/acme/os:2.0", "image_digest": "sha256:" + strings.Repeat("f", 64)})
	if s.CommitTimeout != 120 || s.OCIRef() != "registry.example:5000/acme/os@sha256:"+strings.Repeat("f", 64) {
		t.Errorf("spec = %+v, ref %s", s, s.OCIRef())
	}
	if SpecFrom(map[string]any{}).CommitTimeout != DefaultCommitTimeout || (Spec{Image: "x"}).OCIRef() != "" {
		t.Error("defaults")
	}
	if got := (Spec{Image: "registry.example/os", ImageDigest: "sha256:" + strings.Repeat("1", 64)}).OCIRef(); got != "registry.example/os@sha256:"+strings.Repeat("1", 64) {
		t.Errorf("untagged = %s", got)
	}
}

func TestSystemReadings(t *testing.T) {
	root := t.TempDir()
	write := func(p, s string) {
		_ = os.MkdirAll(filepath.Dir(filepath.Join(root, p)), 0o755)
		_ = os.WriteFile(filepath.Join(root, p), []byte(s), 0o644)
	}
	write("/proc/sys/kernel/random/boot_id", "abc-123\n")
	write("/proc/uptime", "1234.56 4000.00\n")
	if BootID(root) != "abc-123" || Uptime(root) != 1234.56 {
		t.Errorf("boot id %q uptime %v", BootID(root), Uptime(root))
	}
	for mounts, want := range map[string]string{
		"/dev/mmcblk0p2 / ext4 rw,relatime 0 0\n":                                              RootReadWrite,
		"/dev/mmcblk0p2 / ext4 ro,relatime 0 0\n":                                              RootReadOnly,
		"/dev/mmcblk0p2 / ext4 ro 0 0\noverlayroot / overlay rw,lowerdir=/media/root-ro 0 0\n": RootReadOnlyOverlay,
	} {
		write("/proc/mounts", mounts)
		if got := RootMode(root); got != want {
			t.Errorf("RootMode(%q) = %s", mounts, got)
		}
	}
	// Everything in one temp tree is one filesystem: not persistent.
	p := config.DefaultPaths(root)
	for _, d := range PersistentPaths(p) {
		_ = os.MkdirAll(d, 0o755)
	}
	if err := CheckPersistence(root, PersistentPaths(p)); err == nil || !strings.Contains(err.Error(), "root filesystem") {
		t.Errorf("CheckPersistence = %v", err)
	}
}

func TestCapabilities(t *testing.T) {
	root := t.TempDir()
	p := config.DefaultPaths(root)
	st, _ := state.NewStore(t.TempDir())
	statfs := func(string) (uint64, uint64, uint64, bool) { return 100, 50, 40, true }
	if Capabilities(p, st, statfs) != nil {
		t.Fatal("stock device has OS capabilities")
	}
	img := filepath.Join(root, osengine.ImageFile)
	_ = os.MkdirAll(filepath.Dir(img), 0o755)
	_ = os.WriteFile(img, []byte(`{"engine":"mender","artifact_name":"os-1","version":"1.0","board":"raspberrypi4_64"}`), 0o644)
	_ = saveStatus(st, Status{Engine: "mender", Booted: "os-1", Slot: "2", Version: "5.0.1", Explicit: true})
	_ = SaveRecord(st, Record{Phase: PhaseVerifying})
	c := Capabilities(p, st, statfs)
	if c == nil || c.Engine != "mender" || c.Booted != "os-1" || c.ActiveSlot != "2" || c.DataFreeBytes != 40 ||
		c.DeviceType != "raspberrypi4_64" || c.Phase != "verifying" || !c.ExplicitCommit {
		t.Errorf("capabilities = %+v", c)
	}
	if got := DeployKinds([]string{"docker"}, c); !slices.Equal(got, []string{"docker", "os_image"}) {
		t.Errorf("deploy kinds = %v", got)
	}
	if got := DeployKinds([]string{"docker"}, nil); !slices.Equal(got, []string{"docker"}) {
		t.Errorf("stock deploy kinds = %v", got)
	}
}

// fakeEngine is an osengine.Engine for the guard.
type fakeEngine struct {
	st         osengine.State
	rolledBack bool
}

func (f *fakeEngine) Name() string                                   { return f.st.Engine }
func (f *fakeEngine) Caps() osengine.Caps                            { return f.st.Caps }
func (f *fakeEngine) State(context.Context) (osengine.State, error)  { return f.st, nil }
func (f *fakeEngine) Install(context.Context, osengine.Source) error { return nil }
func (f *fakeEngine) Commit(context.Context) error                   { return nil }
func (f *fakeEngine) Rollback(context.Context) error                 { f.rolledBack = true; return nil }

func TestGuard(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	var ran [][]string
	eng := &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-2", Pending: true, Caps: osengine.Caps{ExplicitCommit: true}}}
	g := Guard{Store: st, Engine: eng, Bin: "/usr/local/bin/meteorcli", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		BootID: func() string { return "boot-2" },
		Run: func(_ context.Context, name string, args ...string) ([]byte, error) {
			ran = append(ran, append([]string{name}, args...))
			return nil, nil
		}}
	ctx := context.Background()

	if err := g.Arm(ctx); err != nil || len(ran) != 0 {
		t.Fatalf("idle: %v %v", err, ran)
	}
	_ = SaveRecord(st, Record{ReleaseID: "rel-2", Target: "os-2", Phase: PhaseVerifying, BootID: "boot-1", CommitTimeout: 600})
	if err := g.Arm(ctx); err != nil || len(ran) != 1 || !slices.Contains(ran[0], "--on-active=900s") || ran[0][len(ran[0])-1] != "rel-2" {
		t.Fatalf("arm: %v %v", err, ran)
	}
	if err := g.Expire(ctx, "other-release"); err != nil || eng.rolledBack {
		t.Fatalf("another release expired: %v", err)
	}
	if err := g.Expire(ctx, "rel-2"); err != nil || !eng.rolledBack {
		t.Fatalf("expire: %v", err)
	}
	if last := ran[len(ran)-1]; !slices.Equal(last, []string{"systemctl", "--no-block", "reboot"}) {
		t.Errorf("reboot: %v", last)
	}
	rec, _ := LoadRecord(st)
	if rec.Phase != PhaseRollingBack || rec.BootID != "boot-2" || !strings.Contains(rec.LastError, "guard") {
		t.Errorf("record = %+v", rec)
	}

	// Already committed (the agent did it just before the timer): nothing.
	eng2 := &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-2", Pending: false, Caps: osengine.Caps{ExplicitCommit: true}}}
	_ = SaveRecord(st, Record{ReleaseID: "rel-2", Target: "os-2", Phase: PhaseVerifying, BootID: "boot-1"})
	g.Engine = eng2
	if err := g.Expire(ctx, "rel-2"); err != nil || eng2.rolledBack {
		t.Errorf("committed: %v %v", err, eng2.rolledBack)
	}
}

func TestResumeWithoutADesiredRelease(t *testing.T) {
	ctx := context.Background()
	// Nothing in progress: nothing to do.
	idle := newManager(t, &device{engine: osengine.Mender, booted: "os-1"})
	if _, ok := idle.Resume(ctx); ok {
		t.Error("resumed an idle device")
	}

	// Cancelled during the download: dropped, not busy.
	d := &device{engine: osengine.Mender, booted: "os-1", dlErr: []error{errors.New("slow")}}
	m := newManager(t, d)
	m.Handle(ctx, menderTarget())
	if _, ok := m.Resume(ctx); ok || Busy(m.Store) || !slices.Equal(d.removed, []string{"art-2"}) {
		t.Errorf("download not dropped: busy %v, removed %v", Busy(m.Store), d.removed)
	}

	// Cancelled after the install: the swap still finishes and commits.
	d2 := &device{engine: osengine.Mender, booted: "os-1"}
	m2 := newManager(t, d2)
	m2.Handle(ctx, menderTarget())
	d2.reboot()
	res, ok := m2.Resume(ctx)
	if !ok || res.Status != StatusInSync || !slices.Contains(d2.calls, "os.commit") || Busy(m2.Store) {
		t.Errorf("swap not finished: %+v, calls %v", res, d2.calls)
	}
}
