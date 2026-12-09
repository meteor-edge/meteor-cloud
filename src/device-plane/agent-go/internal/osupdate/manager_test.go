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
	"meteorcloud/meteorcli/internal/localrpc"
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
	// staged is the image a Kairos install staged in this boot (State.Staged).
	staged string
	// onHealth runs when the new OS's health is read (after the swap).
	onHealth func()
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
	st := osengine.State{Engine: d.engine, Booted: d.booted, Pending: d.pending, Staged: d.staged, Caps: d.caps()}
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
		Health: func(_ context.Context, after bool) map[string]string {
			if after && d.onHealth != nil {
				d.onHealth()
			}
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
	bootFile := filepath.Join(root, "/proc/sys/kernel/random/boot_id")
	_ = os.MkdirAll(filepath.Dir(bootFile), 0o755)
	_ = os.WriteFile(bootFile, []byte("boot-b\n"), 0o644)
	// Read before the reboot: names the other slot, so it is not used.
	_ = saveStatus(st, Status{BootID: "boot-a", Engine: "mender", Booted: "os-0", Slot: "3", Version: "5.0.1", Pending: true, Explicit: true})
	if c := Capabilities(p, st, statfs); c.Booted != "os-1" || c.ActiveSlot != "" || c.Pending {
		t.Errorf("a cached state from an earlier boot was used: %+v", c)
	}
	_ = saveStatus(st, Status{BootID: "boot-b", Engine: "mender", Booted: "os-1", Slot: "2", Version: "5.0.1", Explicit: true})
	_ = SaveRecord(st, Record{Phase: PhaseVerifying})
	c := Capabilities(p, st, statfs)
	if c == nil || c.Engine != "mender" || c.Booted != "os-1" || c.ActiveSlot != "2" || c.DataFreeBytes != 40 ||
		c.DeviceType != "raspberrypi4_64" || c.Phase != "verifying" || !c.ExplicitCommit {
		t.Errorf("capabilities = %+v", c)
	}
	if got := DeployKinds([]string{"docker"}, c); !slices.Equal(got, []string{"docker", "os_update"}) {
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

// Recovery paths: restarts at awkward moments, retries, damaged state.

func countCalls(d *device, op string) int {
	n := 0
	for _, c := range d.calls {
		if c == op {
			n++
		}
	}
	return n
}

func TestAnotherEngineWithTheSameArtifactNameIsNotApplied(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-2"}
	m := newManager(t, d)
	tgt := kairosTarget() // artifact_name os-2, engine kairos
	if res := m.Handle(context.Background(), tgt); res.Applied || res.Status != StatusFailed || !strings.Contains(res.Error, "engine") {
		t.Errorf("result = %+v", res)
	}
}

func TestANewReleaseIsNotReportedWithTheOldOnesResult(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget()) // rel-2 staged, rebooting
	d.reboot()
	other := menderTarget()
	other.ReleaseID, other.Revision, other.ArtifactID, other.Spec.ArtifactName = "rel-3", 9, "art-3", "os-3"
	// rel-2 commits in this cycle, but rel-3 is what is desired.
	res := m.Handle(ctx, other)
	if res.Applied || res.Status != StatusUpdating || !strings.Contains(res.Error, "os-2") {
		t.Fatalf("rel-3 result = %+v", res)
	}
	if rec, _ := LoadRecord(m.Store); rec.ReleaseID != "rel-2" || rec.Phase != PhaseCommitted {
		t.Fatalf("record = %+v", rec)
	}
	// The next cycle starts rel-3 itself.
	if res := m.Handle(ctx, other); res.Phase != PhaseRebooting {
		t.Errorf("rel-3 did not start: %+v", res)
	}
}

func TestRegistryCredentialFailureIsRetried(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1"}
	m := newManager(t, d)
	fails := 2
	m.PullCredential = func(context.Context) (string, string, error) {
		if fails > 0 {
			fails--
			return "", "", errors.New("HTTP 503")
		}
		return "device", "pw", nil
	}
	ctx := context.Background()
	for i := 0; i < 2; i++ {
		if res := m.Handle(ctx, kairosTarget()); res.Status != StatusUpdating || res.Phase != PhaseInstalling {
			t.Fatalf("cycle %d = %+v", i, res)
		}
	}
	if res := m.Handle(ctx, kairosTarget()); !res.Reboot || countCalls(d, "os.install") != 1 {
		t.Errorf("after the endpoint recovered = %+v, calls %v", res, d.calls)
	}
}

func TestRestartAfterTheEngineStagedTheImage(t *testing.T) {
	ctx := context.Background()
	// Power lost after mender-update install armed the slot, before
	// "rebooting" was saved: the record still says installing.
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	m.Handle(ctx, menderTarget())
	rec, _ := LoadRecord(m.Store)
	rec.Phase = PhaseInstalling
	_ = SaveRecord(m.Store, rec)

	res := m.Handle(ctx, menderTarget())
	if !res.Reboot || res.Phase != PhaseRebooting || countCalls(d, "os.install") != 1 {
		t.Fatalf("staged image = %+v, calls %v", res, d.calls)
	}

	// The reboot happened too: the target runs as a trial. It is verified, not
	// installed again, and From stays the OS to roll back to.
	rec, _ = LoadRecord(m.Store)
	rec.Phase = PhaseInstalling
	_ = SaveRecord(m.Store, rec)
	d.reboot()
	res = m.Handle(ctx, menderTarget())
	if res.Status != StatusInSync || countCalls(d, "os.install") != 1 {
		t.Fatalf("booted trial = %+v, calls %v", res, d.calls)
	}
	if rec, _ := LoadRecord(m.Store); rec.From != "os-1" {
		t.Errorf("From = %q, want os-1", rec.From)
	}
}

func TestTheHealthBaselineIsKeptBeforeTheInstall(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"},
		failOp: map[string]error{"os.install": context.Canceled}}
	m := newManager(t, d)
	ctx, cancel := context.WithCancel(context.Background())
	cancel() // the agent stops during the install
	m.Handle(ctx, menderTarget())
	rec, _ := LoadRecord(m.Store)
	if !rec.Baseline || rec.PreHealth["web"] != "healthy" {
		t.Errorf("record = %+v", rec)
	}
}

func TestKairosRepinIsRetried(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, kairosTarget())
	d.installed = "" // the new image does not boot
	d.reboot()
	d.failOp = map[string]error{"os.install": errors.New("registry unreachable")}
	res := m.Handle(ctx, kairosTarget())
	if res.Status != StatusUpdating || res.Phase != PhaseRollingBack || !Busy(m.Store) {
		t.Fatalf("failed re-pin = %+v", res)
	}
	d.failOp = nil
	res = m.Handle(ctx, kairosTarget())
	if res.Status != StatusRolledBack || strings.Contains(res.Error, "may return") {
		t.Fatalf("re-pin retried = %+v", res)
	}
	last := d.requests[len(d.requests)-1]
	if last["oci_ref"] != "registry.example/acme/os@sha256:"+strings.Repeat("0", 64) {
		t.Errorf("re-installed %v", last)
	}
}

func TestACommittedOSIsNotRolledBackLater(t *testing.T) {
	// Mender committed, but saving "committed" failed: the record still says
	// verifying. Apps break afterwards and the window passes.
	d := &device{engine: osengine.Mender, booted: "os-2", pending: false, bootID: "boot-9", uptime: 5000,
		health: map[string]string{"web": "unhealthy"}}
	m := newManager(t, d)
	_ = SaveRecord(m.Store, Record{ReleaseID: "rel-2", Revision: 7, Engine: osengine.Mender, Target: "os-2", From: "os-1",
		Phase: PhaseVerifying, VerifyStart: 10, VerifyBootID: "boot-9", CommitTimeout: 600,
		PreHealth: map[string]string{"web": "healthy"}, Baseline: true})
	res := m.Handle(context.Background(), menderTarget())
	if res.Status != StatusInSync || slices.Contains(d.calls, "os.rollback") {
		t.Errorf("result = %+v, calls %v", res, d.calls)
	}
}

func TestKairosRollbackWaitsForTheFallbackEntry(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, kairosTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	m.Handle(ctx, kairosTarget())
	d.uptime += 301
	d.failOp = map[string]error{"os.rollback": errors.New("bootentry failed")}
	res := m.Handle(ctx, kairosTarget())
	if res.Reboot || res.Phase != PhaseRollingBack || !strings.Contains(res.Error, "trying again") {
		t.Fatalf("rebooted without a fallback: %+v", res)
	}
	// The intent is saved before the engine changes, so the commit gate is
	// not entered again even when the workload recovers.
	if rec, _ := LoadRecord(m.Store); rec.Phase != PhaseRollingBack || rec.Fallback {
		t.Fatalf("record after a failed selection: %+v", rec)
	}
	d.health["web"] = "healthy"
	d.failOp = nil
	if res := m.Handle(ctx, kairosTarget()); !res.Reboot || res.Phase != PhaseRollingBack {
		t.Errorf("retry = %+v", res)
	}
}

func TestAWorkloadRemovedDuringTheSwapDoesNotBlockTheCommit(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy", "old": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	delete(d.health, "old") // no longer installed
	d.reboot()
	if res := m.Handle(ctx, menderTarget()); res.Status != StatusInSync {
		t.Errorf("result = %+v", res)
	}
}

func TestEachBootGetsAFullCommitWindow(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	d.uptime = 30
	m.Handle(ctx, menderTarget()) // verification starts at uptime 30
	// Another boot of the new OS (a power cut): uptime is past the old window
	// on the first look, but this boot has not had its window yet.
	d.bootID, d.uptime = "boot-again", 700
	if res := m.Handle(ctx, menderTarget()); res.Phase != PhaseVerifying || slices.Contains(d.calls, "os.rollback") {
		t.Errorf("rolled back on the first look of a new boot: %+v", res)
	}
}

func damage(t *testing.T, st *state.Store) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(st.Dir(), recordFile), []byte("{not json"), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestADamagedRecordKeepsTheHold(t *testing.T) {
	ctx := context.Background()
	// An uncommitted Mender trial: back to the committed OS.
	d := &device{engine: osengine.Mender, booted: "os-2", pending: true}
	m := newManager(t, d)
	damage(t, m.Store)
	if !Busy(m.Store) {
		t.Fatal("a damaged record reads as idle")
	}
	// A second read sees the Lost record: still busy.
	if !Busy(m.Store) {
		t.Fatal("the record reads as idle once the damaged file is moved aside")
	}
	res, ok := m.Resume(ctx)
	if !ok || !res.Reboot || !slices.Contains(d.calls, "os.rollback") || !Busy(m.Store) {
		t.Fatalf("trial = %+v, calls %v", res, d.calls)
	}
	d.reboot()
	if _, ok := m.Resume(ctx); !ok || Busy(m.Store) {
		t.Errorf("hold not released after the rollback reboot")
	}

	// Nothing pending: the device keeps what it runs and the hold ends.
	d2 := &device{engine: osengine.Kairos, booted: "os-2"}
	m2 := newManager(t, d2)
	damage(t, m2.Store)
	res = m2.Handle(ctx, kairosTarget())
	if res.Reboot || Busy(m2.Store) || slices.Contains(d2.calls, "os.rollback") {
		t.Errorf("idle engine = %+v, busy %v", res, Busy(m2.Store))
	}
}

func TestTheInstallWaitsForAnAgentUpdateThatStartedDuringTheDownload(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", dlErr: []error{errors.New("slow")}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget()) // downloading, not busy
	agentUpdate := true
	m.AgentUpdatePending = func() bool { return agentUpdate }
	res := m.Handle(ctx, menderTarget())
	if res.Phase != PhaseDownloading || slices.Contains(d.calls, "os.install") || Busy(m.Store) {
		t.Fatalf("installed under an agent update: %+v", res)
	}
	agentUpdate = false
	if res := m.Handle(ctx, menderTarget()); !res.Reboot {
		t.Errorf("after the agent update = %+v", res)
	}
}

func TestAdmitExcludes(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	inside := make(chan struct{})
	release := make(chan struct{})
	go func() {
		_ = Admit(st, func() error { close(inside); <-release; return nil })
	}()
	<-inside
	entered := make(chan struct{})
	go func() { _ = Admit(st, func() error { close(entered); return nil }) }()
	select {
	case <-entered:
		t.Fatal("two admissions at once")
	case <-time.After(200 * time.Millisecond):
	}
	close(release)
	<-entered
}

// failingEngine fails Rollback.
type failingEngine struct{ fakeEngine }

func (f *failingEngine) Rollback(context.Context) error { return errors.New("bootentry failed") }

type stateErrEngine struct{ fakeEngine }

func (f *stateErrEngine) State(context.Context) (osengine.State, error) {
	return osengine.State{}, errors.New("mender-update: no state")
}

func TestGuardRebootsOnlyWithAFallback(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	var ran [][]string
	eng := &failingEngine{fakeEngine{st: osengine.State{Engine: "kairos", Booted: "os-2", Caps: osengine.Caps{}}}}
	boot := "boot-2"
	g := Guard{Store: st, Engine: eng, Bin: "/usr/local/bin/meteorcli", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		BootID: func() string { return boot },
		Run: func(_ context.Context, name string, args ...string) ([]byte, error) {
			ran = append(ran, append([]string{name}, args...))
			return nil, nil
		}}
	ctx := context.Background()
	_ = SaveRecord(st, Record{ReleaseID: "rel-k", Target: "os-2", Phase: PhaseVerifying, BootID: "boot-1"})
	if err := g.Arm(ctx); err != nil || !slices.Contains(ran[0], "--property=Restart=on-failure") {
		t.Fatalf("arm: %v %v", err, ran)
	}
	if err := g.Expire(ctx, "rel-k"); err == nil {
		t.Fatal("Kairos expiry without a fallback succeeded")
	}
	for _, r := range ran {
		if r[0] == "systemctl" {
			t.Fatalf("rebooted without a fallback: %v", ran)
		}
	}
	if rec, _ := LoadRecord(st); rec.Phase != PhaseRollingBack || rec.Fallback {
		t.Errorf("the rollback intent was not kept: %+v", rec)
	}

	// Mender: a failed reboot request keeps the rollback record; the unit's
	// retry in the same boot asks only for the reboot again.
	_ = SaveRecord(st, Record{ReleaseID: "rel-k", Target: "os-2", Phase: PhaseVerifying, BootID: "boot-1"})
	ran = nil
	failReboot := true
	g.Engine = &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-2", Pending: true, Caps: osengine.Caps{ExplicitCommit: true}}}
	g.Run = func(_ context.Context, name string, args ...string) ([]byte, error) {
		ran = append(ran, append([]string{name}, args...))
		if name == "systemctl" && failReboot {
			return nil, errors.New("reboot refused")
		}
		return nil, nil
	}
	if err := g.Expire(ctx, "rel-k"); err == nil {
		t.Fatal("a failed reboot was not reported")
	}
	if rec, _ := LoadRecord(st); rec.Phase != PhaseRollingBack || !rec.Fallback || rec.BootID != "boot-2" {
		t.Fatalf("after a failed reboot the record is %+v", rec)
	}
	failReboot = false
	ran = nil
	g.Engine = &failingEngine{} // a retry must not select the fallback again
	if err := g.Expire(ctx, "rel-k"); err != nil {
		t.Fatal(err)
	}
	if len(ran) != 1 || ran[0][0] != "systemctl" {
		t.Fatalf("retry = %v", ran)
	}
	// After the reboot (another boot), a late retry does nothing.
	boot, ran = "boot-3", nil
	if err := g.Expire(ctx, "rel-k"); err != nil || len(ran) != 0 {
		t.Fatalf("retry after the reboot: %v %v", err, ran)
	}
	boot = "boot-2"

	// An unreadable engine state is retried, never taken for a trial.
	_ = SaveRecord(st, Record{ReleaseID: "rel-k", Target: "os-2", From: "os-1", Phase: PhaseVerifying, BootID: "boot-1"})
	g.Engine, ran = &stateErrEngine{}, nil
	if err := g.Expire(ctx, "rel-k"); err == nil || len(ran) != 0 {
		t.Fatalf("expiry with an unreadable engine: %v %v", err, ran)
	}
	// Mender already returned to the previous OS: nothing to do.
	g.Engine = &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-1", Caps: osengine.Caps{ExplicitCommit: true}}}
	if err := g.Expire(ctx, "rel-k"); err != nil || len(ran) != 0 {
		t.Fatalf("expiry on the previous OS: %v %v", err, ran)
	}

	// A committed OS is never rolled back by a late expiry.
	_ = SaveRecord(st, Record{ReleaseID: "rel-k", Target: "os-2", Phase: PhaseVerifying, BootID: "boot-1"})
	g.Engine = &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-2", Caps: osengine.Caps{ExplicitCommit: true}}}
	ran = nil
	if err := g.Expire(ctx, "rel-k"); err != nil || len(ran) != 0 {
		t.Fatalf("expiry after the commit: %v %v", err, ran)
	}

	// An unknown boot id is an error, never a reboot.
	boot = ""
	if err := g.Arm(ctx); err == nil {
		t.Error("armed with an unknown boot id")
	}
}

func TestAnUnreadableBootIDKeepsTheInstallRecoverable(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	d.bootID = "" // cannot be read while the image is staged
	m.Deps.BootID = func() string { return d.bootID }
	res := m.Handle(ctx, menderTarget())
	if res.Reboot || res.Phase != PhaseInstalling {
		t.Fatalf("staged with no boot id = %+v", res)
	}
	d.bootID = "boot-0"
	installs := countCalls(d, "os.install")
	res = m.Handle(ctx, menderTarget())
	if !res.Reboot || res.Phase != PhaseRebooting {
		t.Fatalf("once the boot id reads = %+v", res)
	}
	if n := countCalls(d, "os.install"); n != installs {
		t.Errorf("installed again: %d installs, want %d", n, installs)
	}
	// An unreadable id during the reboot wait is not a new boot.
	d.bootID = ""
	if res := m.Handle(ctx, menderTarget()); res.Status == StatusFailed || res.Phase != PhaseRebooting {
		t.Errorf("unreadable id read as a boot change: %+v", res)
	}
}

func TestAStagedRebootIsAskedAgainWithoutEngineState(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	if res := m.Handle(ctx, menderTarget()); !res.Reboot {
		t.Fatalf("first = %+v", res)
	}
	d.failOp = map[string]error{"os.state": errors.New("fw_printenv: no environment")}
	d.now = d.now.Add(time.Hour) // past the reboot retry interval
	if res := m.Handle(ctx, menderTarget()); !res.Reboot || res.Phase != PhaseRebooting {
		t.Errorf("reboot not asked again with an unreadable engine state: %+v", res)
	}
}

func TestLostRecoveryRollsBackAgainWhileStillPending(t *testing.T) {
	ctx := context.Background()
	d := &device{engine: osengine.Mender, booted: "os-2", pending: true}
	m := newManager(t, d)
	damage(t, m.Store)
	d.failOp = map[string]error{"os.rollback": errors.New("fw_setenv failed")}
	if res, _ := m.Resume(ctx); !res.Reboot {
		t.Fatalf("first = %+v", res)
	}
	// The rollback did not take: the next boot is the trial again.
	d.bootID = "boot-9"
	if res, _ := m.Resume(ctx); !res.Reboot || !Busy(m.Store) {
		t.Fatalf("still pending after the reboot = %+v busy %v", res, Busy(m.Store))
	}
}

func TestAnInstallThatOutlivesTheCallIsAwaited(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	// The call times out while the engine keeps writing the slot.
	d.failOp = map[string]error{"os.install": fmt.Errorf("helper os.install: os.install: no answer: %w", os.ErrDeadlineExceeded)}
	res := m.Handle(ctx, menderTarget())
	if res.Status != StatusUpdating || res.Phase != PhaseInstalling || res.Reboot {
		t.Fatalf("lost answer = %+v", res)
	}
	// The next try finds it still running.
	d.failOp = map[string]error{"os.install": localrpc.Errorf(localrpc.CodeRunning, "the OS engine's install is still running")}
	if res := m.Handle(ctx, menderTarget()); res.Status != StatusUpdating || res.Phase != PhaseInstalling {
		t.Fatalf("still running = %+v", res)
	}
	// It finished: the image is staged, and the reboot follows without a second install.
	d.failOp, d.installed, d.pending = nil, "os-2", true
	before := countCalls(d, "os.install")
	res = m.Handle(ctx, menderTarget())
	if !res.Reboot || res.Phase != PhaseRebooting || countCalls(d, "os.install") != before {
		t.Fatalf("after the install = %+v (installs %d → %d)", res, before, countCalls(d, "os.install"))
	}
	// A real install failure still fails.
	d2 := &device{engine: osengine.Mender, booted: "os-1", failOp: map[string]error{"os.install": errors.New("failed: artifact is corrupt")}}
	if res := newManager(t, d2).Handle(ctx, menderTarget()); res.Status != StatusFailed {
		t.Errorf("a broken install = %+v", res)
	}
}

func TestANewDeployAdoptsTheImageAFailedAttemptStaged(t *testing.T) {
	ctx := context.Background()
	run := func(t *testing.T, next Target) (Result, *device) {
		d := &device{engine: osengine.Mender, booted: "os-1",
			failOp: map[string]error{"os.install": errors.New("failed: unit already loaded")}}
		m := newManager(t, d)
		if res := m.Handle(ctx, menderTarget()); res.Status != StatusFailed {
			t.Fatalf("first attempt = %+v", res)
		}
		// The engine finished writing the slot after the attempt failed.
		d.failOp, d.installed, d.pending = nil, "os-2", true
		before := countCalls(d, "os.install")
		res := m.Handle(ctx, next)
		if countCalls(d, "os.install") != before {
			t.Errorf("installed again")
		}
		return res, d
	}
	// The same image in a new deploy: reboot into it.
	again := menderTarget()
	again.Revision++
	if res, _ := run(t, again); !res.Reboot || res.Phase != PhaseRebooting {
		t.Errorf("same image = %+v", res)
	}
	// Another image: refused, the staged one is left alone.
	other := menderTarget()
	other.Revision++
	other.ArtifactID, other.SHA256 = "art-3", strings.Repeat("b", 64)
	if res, _ := run(t, other); res.Status != StatusFailed || res.Reboot || !strings.Contains(res.Error, "not committed") {
		t.Errorf("another image = %+v", res)
	}
}

func TestARefusedDeployKeepsTheRecordOfTheStagedImage(t *testing.T) {
	ctx := context.Background()
	d := &device{engine: osengine.Mender, booted: "os-1",
		failOp: map[string]error{"os.install": errors.New("failed: unit already loaded")}}
	m := newManager(t, d)
	m.Handle(ctx, menderTarget())
	d.failOp, d.installed, d.pending = nil, "os-2", true
	other := menderTarget()
	other.Revision, other.ArtifactID, other.SHA256 = 8, "art-3", strings.Repeat("b", 64)
	if res := m.Handle(ctx, other); res.Status != StatusFailed {
		t.Fatalf("another image = %+v", res)
	}
	// The image that was staged can still be deployed again and adopted.
	again := menderTarget()
	again.Revision = 9
	if res := m.Handle(ctx, again); !res.Reboot {
		t.Errorf("after a refused deploy = %+v", res)
	}
}

func TestANullRecordKeepsTheHold(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	if err := os.WriteFile(filepath.Join(st.Dir(), recordFile), []byte("null"), 0o600); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		if !Busy(st) {
			t.Fatalf("read %d: a null record reads as idle", i+1)
		}
	}
	if rec, err := LoadRecord(st); err != nil || !rec.Lost {
		t.Errorf("record = %+v, %v", rec, err)
	}
}

func TestExhaustedLostRecoveryKeepsTheHold(t *testing.T) {
	ctx := context.Background()
	d := &device{engine: osengine.Mender, booted: "os-2", pending: true}
	m := newManager(t, d)
	damage(t, m.Store)
	d.failOp = map[string]error{"os.rollback": errors.New("fw_setenv failed")}
	for i := 0; i < lostAttempts; i++ {
		if res, _ := m.Resume(ctx); !res.Reboot {
			t.Fatalf("attempt %d = %+v", i+1, res)
		}
		d.bootID = fmt.Sprintf("boot-%d", 10+i) // the rollback did not take
	}
	res, ok := m.Resume(ctx)
	if !ok || res.Reboot || res.Status != StatusFailed || !strings.Contains(res.Error, "Check the device") {
		t.Fatalf("exhausted = %+v", res)
	}
	if !Busy(m.Store) {
		t.Fatal("the hold ended while the trial is still pending")
	}
	if res, _ := m.Resume(ctx); res.Reboot || !Busy(m.Store) {
		t.Fatalf("again = %+v", res)
	}
	d.pending = false // resolved by hand
	if _, ok := m.Resume(ctx); !ok || Busy(m.Store) {
		t.Error("the hold stays once nothing is pending")
	}
}

func TestAnUnknownBootIDNeverAsksForAReboot(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	if res := m.Handle(ctx, menderTarget()); !res.Reboot {
		t.Fatalf("first = %+v", res)
	}
	d.bootID = ""
	d.now = d.now.Add(time.Hour)
	if res := m.Handle(ctx, menderTarget()); res.Reboot || res.Phase != PhaseRebooting {
		t.Errorf("unknown boot id = %+v", res)
	}
}

func TestResumeAsksForTheStagedRebootAgainWithoutEngineState(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	if res := m.Handle(ctx, menderTarget()); !res.Reboot {
		t.Fatalf("first = %+v", res)
	}
	d.failOp = map[string]error{"os.state": errors.New("fw_printenv: no environment")}
	d.now = d.now.Add(time.Hour)
	if res, ok := m.Resume(ctx); !ok || !res.Reboot {
		t.Errorf("resume = %+v", res)
	}
}

func TestAKairosImageStagedInThisBootIsNotInstalledAgain(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	target := kairosTarget()
	ref := target.Spec.OCIRef()
	// The install finished but saving "rebooting" failed: the record still says installing.
	_ = SaveRecord(m.Store, Record{ReleaseID: target.ReleaseID, Revision: target.Revision, Engine: osengine.Kairos,
		Target: "os-2", From: "os-1", OCIRef: ref, Phase: PhaseInstalling, Baseline: true})
	d.staged = ref
	res := m.Handle(ctx, target)
	if !res.Reboot || res.Phase != PhaseRebooting || slices.Contains(d.calls, "os.install") {
		t.Fatalf("staged image = %+v, calls %v", res, d.calls)
	}
}

func TestAGuardRollbackIsNotCommittedOver(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, kairosTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	m.Handle(ctx, kairosTarget()) // verifying
	// The workload recovers, but while its health is read (after Handle loaded
	// the verifying record) the guard rolls back.
	d.health["web"] = "healthy"
	d.onHealth = func() {
		d.onHealth = nil
		rec, _ := LoadRecord(m.Store)
		rec.Phase, rec.BootID, rec.Fallback = PhaseRollingBack, d.bootID, true
		_ = SaveRecord(m.Store, rec)
	}
	res := m.Handle(ctx, kairosTarget())
	if res.Status == StatusInSync || res.Applied || res.Phase != PhaseRollingBack {
		t.Fatalf("committed over the guard's rollback: %+v", res)
	}
	if rec, _ := LoadRecord(m.Store); rec.Phase != PhaseRollingBack || !rec.Fallback {
		t.Errorf("the guard's record was replaced: %+v", rec)
	}
}

func TestAPassAfterTheCommitWindowDoesNotCommit(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	m.Handle(ctx, menderTarget()) // verification starts at uptime 30
	d.health["web"], d.uptime = "healthy", 640
	res := m.Handle(ctx, menderTarget())
	if res.Applied || slices.Contains(d.calls, "os.commit") || !res.Reboot || res.Phase != PhaseRollingBack {
		t.Fatalf("a check that passed after the window committed: %+v, calls %v", res, d.calls)
	}
}

func TestAnUnknownBootIDDoesNotEndTheCommitWindow(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1", health: map[string]string{"web": "healthy"}}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	d.health["web"] = "unhealthy"
	m.Handle(ctx, menderTarget()) // verification starts at uptime 30
	// Another boot, whose id cannot be read yet, past the old boot's window.
	d.bootID, d.uptime = "", 700
	if res := m.Handle(ctx, menderTarget()); res.Phase != PhaseVerifying || slices.Contains(d.calls, "os.rollback") {
		t.Errorf("rolled back without knowing the boot: %+v", res)
	}
}

func TestAnEarlierReleaseFinishedLaterIsReturnedAsCommitted(t *testing.T) {
	d := &device{engine: osengine.Mender, booted: "os-1"}
	m := newManager(t, d)
	ctx := context.Background()
	m.Handle(ctx, menderTarget())
	d.reboot()
	next := Target{ReleaseID: "rel-3", Version: "3.0", Revision: 8, ArtifactID: "art-3", SHA256: strings.Repeat("b", 64),
		Spec: Spec{Engine: osengine.Mender, ArtifactName: "os-3", CommitTimeout: 600}}
	res := m.Handle(ctx, next)
	if res.Applied || res.Committed == nil || res.Committed.ReleaseID != "rel-2" || res.Committed.Target != "os-2" {
		t.Fatalf("finishing rel-2 = %+v (committed %+v)", res, res.Committed)
	}
}

func TestAnInstallRecordsTheBootItBeganIn(t *testing.T) {
	d := &device{engine: osengine.Kairos, booted: "os-1", failOp: map[string]error{"os.install": errors.New("registry down")}}
	m := newManager(t, d)
	m.Handle(context.Background(), kairosTarget())
	if rec, _ := LoadRecord(m.Store); rec.BootID != "boot-0" {
		t.Errorf("installing record = %+v", rec)
	}
}

func TestGuardSeesAnInstallThatBootedBeforeItsRecord(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	var ran [][]string
	eng := &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-1", Pending: true, Caps: osengine.Caps{ExplicitCommit: true}}}
	g := Guard{Store: st, Engine: eng, Bin: "/usr/local/bin/meteorcli", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		BootID: func() string { return "boot-2" },
		Run: func(_ context.Context, name string, args ...string) ([]byte, error) {
			ran = append(ran, append([]string{name}, args...))
			return nil, nil
		}}
	ctx := context.Background()
	// Power was cut after the engine staged os-2, before "rebooting" was saved.
	_ = SaveRecord(st, Record{ReleaseID: "rel-2", Target: "os-2", From: "os-1", Phase: PhaseInstalling, BootID: "boot-1", CommitTimeout: 600})
	if err := g.Arm(ctx); err != nil || len(ran) != 1 {
		t.Fatalf("arm: %v %v", err, ran)
	}
	// Still on os-1 (installing again, pending): not the guard's to undo.
	if err := g.Expire(ctx, "rel-2"); err != nil || eng.rolledBack {
		t.Fatalf("expired an install on the old OS: %v", err)
	}
	eng.st.Booted = "os-2"
	if err := g.Expire(ctx, "rel-2"); err != nil || !eng.rolledBack {
		t.Fatalf("expire on the unconfirmed new OS: %v", err)
	}
	if rec, _ := LoadRecord(st); rec.Phase != PhaseRollingBack || rec.BootID != "boot-2" || !rec.Fallback {
		t.Errorf("record = %+v", rec)
	}
}

func TestGuardWaitsForTheAgentsCommitWindow(t *testing.T) {
	st, _ := state.NewStore(t.TempDir())
	eng := &fakeEngine{st: osengine.State{Engine: "mender", Booted: "os-2", Pending: true, Caps: osengine.Caps{ExplicitCommit: true}}}
	uptime := 905.0
	g := Guard{Store: st, Engine: eng, Bin: "/usr/local/bin/meteorcli", Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
		BootID: func() string { return "boot-2" },
		Uptime: func() float64 { return uptime },
		Run:    func(context.Context, string, ...string) ([]byte, error) { return nil, nil }}
	ctx := context.Background()
	// The timer fired at uptime 905; the agent's window began at 370 and closes at 970.
	_ = SaveRecord(st, Record{ReleaseID: "rel-2", Target: "os-2", From: "os-1", Phase: PhaseVerifying, BootID: "boot-1",
		VerifyStart: 370, VerifyBootID: "boot-2", CommitTimeout: 600})
	if err := g.Expire(ctx, "rel-2"); err == nil || eng.rolledBack {
		t.Fatalf("rolled back inside the agent's window: %v", err)
	}
	uptime = 975
	if err := g.Expire(ctx, "rel-2"); err != nil || !eng.rolledBack {
		t.Fatalf("after the window: %v", err)
	}
}
