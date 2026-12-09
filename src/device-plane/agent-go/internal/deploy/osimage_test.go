package deploy

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/osupdate"
)

const (
	relOS1 = "33333333-3333-3333-3333-333333333333"
	artOS  = "cccccccc-cccc-cccc-cccc-cccccccccccc"
)

var osImage = []byte("a .mender artifact (simulated)\n")

// osHelper adds a Mender engine and a reboot to the fake helper.
type osHelper struct {
	*fakeHost
	booted  string
	pending bool
	armed   string
	reboots int
}

func (o *osHelper) Call(ctx context.Context, op string, params, out any) error {
	switch op {
	case "os.state", "os.install", "os.commit", "os.rollback", "power.reboot":
	default:
		return o.fakeHost.Call(ctx, op, params, out)
	}
	raw, _ := json.Marshal(params)
	o.fakeHost.mu.Lock()
	o.fakeHost.calls = append(o.fakeHost.calls, op)
	o.fakeHost.params[op] = append(o.fakeHost.params[op], raw)
	o.fakeHost.mu.Unlock()
	switch op {
	case "power.reboot":
		o.reboots++
		return nil
	case "os.install":
		o.armed, o.pending = "meteor-os-2", true
	case "os.commit":
		o.pending = false
	}
	st := osengine.State{Engine: osengine.Mender, Booted: o.booted, Pending: o.pending,
		Caps: osengine.Caps{ExplicitCommit: true, PersistentRollback: true, Sources: []string{osengine.SourceFile}}}
	b, _ := json.Marshal(osengine.Response{OK: true, State: &st})
	return json.Unmarshal(b, out)
}

// newOSEnv is newEnv on an A/B device running meteor-os-1.
func newOSEnv(t *testing.T) (*env, *osHelper) {
	t.Helper()
	e := newEnv(t)
	root := e.d.Paths.Root
	write := func(p, s string) {
		t.Helper()
		full := filepath.Join(root, p)
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(s), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	write(osengine.ImageFile, `{"engine":"mender","artifact_name":"meteor-os-1"}`)
	write("/proc/sys/kernel/random/boot_id", "boot-1\n")
	write("/proc/uptime", "100.0 100.0\n")
	o := &osHelper{fakeHost: e.host, booted: "meteor-os-1"}
	e.m = &Module{Helper: o, clock: e.m.clock, probe: e.m.probe}
	e.m.setup(e.d)
	return e, o
}

func (o *osHelper) rebootInto(t *testing.T, root string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(root, "/proc/sys/kernel/random/boot_id"), []byte("boot-2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "/proc/uptime"), []byte("20.0 20.0\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if o.pending && o.armed != "" {
		o.booted = o.armed
	}
	o.armed = ""
}

// lastOS is the last full report for the os workload the server received
// (progress-only heartbeats have no phase), or the one in the outbox.
func lastOS(e *env) report {
	var last report
	for _, c := range e.cp.Calls("POST", "/api/v1/agent/heartbeat") {
		list, _ := c.Body["software_report"].([]any)
		for _, r := range list {
			m, ok := r.(map[string]any)
			if !ok || m["workload_key"] != "os" {
				continue
			}
			if _, hasPhase := m["phase"]; hasPhase || m["sync_status"] != statusUpdating {
				last = report(m)
			}
		}
	}
	if r, ok := e.pending()["os"]; ok {
		last = r
	}
	return last
}

func osItem(revision int) map[string]any {
	return map[string]any{
		"workload_key": "os", "kind": "os_update", "deployment_id": relOS1,
		"artifact_version": "2.0", "artifact_id": artOS, "artifact_sha256": sha(osImage), "revision": revision,
		"spec": map[string]any{"engine": "mender", "artifact_name": "meteor-os-2", "commit_timeout_seconds": float64(600)},
	}
}

func TestOSUpdateEndToEnd(t *testing.T) {
	e, o := newOSEnv(t)
	app := dockerItem(rel1, "1.0.0", 1, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	e.desire(osItem(5), app)
	e.artifact(artOS, osImage)

	// Cycle 1: download, install into the inactive slot, reboot. The app waits.
	reports := e.cycle()
	if got := lastOS(e); got.status() != statusUpdating || got["phase"] != "rebooting" {
		t.Fatalf("os report %v", got)
	}
	if o.reboots != 1 {
		t.Fatalf("reboots = %d (calls %v)", o.reboots, e.host.calls)
	}
	var install map[string]any
	e.host.last(t, "os.install", &install)
	if install["artifact_id"] != artOS || install["sha256"] != sha(osImage) || install["engine"] != "mender" {
		t.Errorf("os.install %v", install)
	}
	if e.host.count("docker.run") != 0 || reports["demo-app"].status() != statusPending {
		t.Errorf("app applied during the OS swap: %v, report %v", e.host.calls, reports["demo-app"])
	}
	if !osupdate.Busy(e.d.State) {
		t.Error("not busy while rebooting")
	}

	// Cycle 2, on the new OS: the gate passes, commit, then the app goes on.
	o.rebootInto(t, e.d.Paths.Root)
	reports = e.cycle()
	got := reports["os"]
	if got.status() != statusInSync || got.health() != "healthy" || got["installed_deployment_id"] != relOS1 || got["revision"] == nil {
		t.Fatalf("os report after reboot %v", got)
	}
	if e.host.count("os.commit") != 1 || o.pending {
		t.Errorf("not committed: %v", e.host.calls)
	}
	if reports["demo-app"].status() != statusInSync || e.host.count("docker.run") != 1 {
		t.Errorf("app after the OS update: %v", reports["demo-app"])
	}
	if _, err := os.Stat(filepath.Join(e.d.Paths.ArtifactsDir, artOS)); !os.IsNotExist(err) {
		t.Error("OS image kept after the commit")
	}

	// Cycle 3: steady, no second install, no reboot.
	if r := e.cycle()["os"]; r.status() != statusInSync || e.host.count("os.install") != 1 || o.reboots != 1 {
		t.Errorf("steady %v, calls %v", r, e.host.calls)
	}
	applied, _ := e.m.applied.load()
	if applied["os"].ReleaseID != relOS1 || applied["os"].Revision != 5 {
		t.Errorf("applied = %+v", applied["os"])
	}
}

func TestOSReleaseOnAStockDevice(t *testing.T) {
	e := newEnv(t)
	e.desire(osItem(1))
	got := e.cycle()["os"]
	if got.status() != statusFailed || got.lastError() == "" {
		t.Fatalf("report %v", got)
	}
	if slices.Contains(e.host.calls, "os.install") {
		t.Error("stock device ran an OS install")
	}
}

func TestOSImageChecksumMismatchFails(t *testing.T) {
	e, o := newOSEnv(t)
	item := osItem(2)
	item["artifact_sha256"] = sha([]byte("something else"))
	e.desire(item)
	e.artifact(artOS, osImage)
	e.cycle()
	got := lastOS(e)
	if got.status() != statusFailed || e.host.count("os.install") != 0 || o.reboots != 0 {
		t.Fatalf("report %v, calls %v", got, e.host.calls)
	}
}

func TestOSReleaseCancelledMidSwapStillFinishes(t *testing.T) {
	e, o := newOSEnv(t)
	app := dockerItem(rel1, "1.0.0", 1, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	e.desire(osItem(5), app)
	e.artifact(artOS, osImage)
	e.cycle()
	if o.reboots != 1 || !osupdate.Busy(e.d.State) {
		t.Fatalf("not swapping: reboots %d", o.reboots)
	}

	// The OS deploy is cancelled while the device reboots: the new OS is
	// committed anyway, and the app is no longer held back.
	e.desire(app)
	o.rebootInto(t, e.d.Paths.Root)
	reports := e.cycle()
	if e.host.count("os.commit") != 1 || osupdate.Busy(e.d.State) {
		t.Fatalf("swap not finished: %v", e.host.calls)
	}
	if reports["demo-app"].status() != statusInSync || e.host.count("docker.run") != 1 {
		t.Errorf("app still held back: %v", reports["demo-app"])
	}
}

// installApp runs one cycle with only app desired, so it is installed and
// healthy before the OS update starts.
func installApp(t *testing.T, e *env, app map[string]any) {
	t.Helper()
	e.desire(app)
	if got := e.cycle()["demo-app"]; got.status() != statusInSync || got.health() != "healthy" {
		t.Fatalf("app not installed: %v", got)
	}
}

func TestOSGateInstallsAnAppTheSwapLost(t *testing.T) {
	e, o := newOSEnv(t)
	app := dockerItem(rel1, "1.0.0", 1, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	installApp(t, e, app)
	e.desire(osItem(5), app)
	e.artifact(artOS, osImage)
	e.cycle()
	runs := e.host.count("docker.run")

	// The new OS comes up without the app (it lived on the old root): the
	// gate installs it again from its applied record, then commits.
	o.rebootInto(t, e.d.Paths.Root)
	e.host.mu.Lock()
	delete(e.host.containers, "demo-app")
	e.host.mu.Unlock()
	reports := e.cycle()
	if reports["os"].status() != statusInSync || e.host.count("os.commit") != 1 {
		t.Fatalf("os report %v, calls %v", reports["os"], e.host.calls)
	}
	if e.host.count("docker.run") != runs+1 {
		t.Errorf("app not installed again before the gate: %d runs", e.host.count("docker.run")-runs)
	}
}

func TestOSGateProbesTheInstalledRevision(t *testing.T) {
	e, o := newOSEnv(t)
	app := dockerItem(rel1, "1.0.0", 1, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	installApp(t, e, app)
	e.desire(osItem(5), app)
	e.artifact(artOS, osImage)
	e.cycle()

	// Revision 2 becomes desired during the swap: revision 1 still runs and
	// is what the gate checks; the commit does not wait for the timeout.
	app2 := dockerItem(rel1, "1.0.0", 2, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	e.desire(osItem(5), app2)
	o.rebootInto(t, e.d.Paths.Root)
	if got := e.cycle()["os"]; got.status() != statusInSync {
		t.Fatalf("os report %v", got)
	}
}

func TestHeldBackReportsCarryTheRevision(t *testing.T) {
	e, _ := newOSEnv(t)
	app := dockerItem(rel1, "1.0.0", 4, map[string]any{"container_name": "demo-app", "image": "demo/app:1.0"})
	e.desire(osItem(5), app)
	e.artifact(artOS, osImage)
	got := e.cycle()["demo-app"]
	if got.status() != statusPending || fmt.Sprint(got["revision"]) != "4" {
		t.Errorf("held-back report %v", got)
	}
}

func TestAnOSReleaseFinishedAfterANewerDeployIsTheInstalledOS(t *testing.T) {
	e, o := newOSEnv(t)
	e.desire(osItem(5))
	e.artifact(artOS, osImage)
	e.cycle()
	if o.reboots != 1 {
		t.Fatalf("not swapping: reboots %d", o.reboots)
	}
	// A newer OS deploy arrives while the device reboots into meteor-os-2.
	newer := osItem(6)
	newer["deployment_id"] = "c5f6a7b8-0000-4000-8000-000000000006"
	newer["spec"] = map[string]any{"engine": "mender", "artifact_name": "meteor-os-3", "commit_timeout_seconds": float64(600)}
	e.desire(newer)
	o.rebootInto(t, e.d.Paths.Root)
	e.cycle()
	if e.host.count("os.commit") != 1 {
		t.Fatalf("meteor-os-2 not committed: %v", e.host.calls)
	}
	var got report
	for _, c := range e.cp.Calls("POST", "/api/v1/agent/heartbeat") {
		list, _ := c.Body["software_report"].([]any)
		for _, r := range list {
			if m, ok := r.(map[string]any); ok && m["workload_key"] == "os" && m["revision"] == float64(6) {
				got = report(m)
			}
		}
	}
	if r, ok := e.pending()["os"]; ok {
		got = r
	}
	if got.status() == statusInSync || got["installed_deployment_id"] != relOS1 {
		t.Errorf("report for the newer deploy = %v", got)
	}
	applied, err := e.m.applied.load()
	if err != nil || applied["os"].ReleaseID != relOS1 || applied["os"].Item.spec()["artifact_name"] != "meteor-os-2" {
		t.Errorf("applied OS = %+v (%v)", applied["os"], err)
	}
}
