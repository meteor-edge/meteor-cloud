package deploy

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/credstore"
	"meteorcloud/meteorcli/internal/helper"
	wl "meteorcloud/meteorcli/internal/workload"
)

func (e *env) uninstaller() Uninstaller {
	return Uninstaller{State: e.d.State, Paths: e.d.Paths, Helper: e.host}
}

func TestUninstallRemovesTheWorkloadAndForgetsIt(t *testing.T) {
	e := newEnv(t)
	it := dockerItem(rel1, "1.0.0", 3, map[string]any{"container_name": "demo-app"})
	it["artifact_id"], it["artifact_sha256"] = art1, sha(tarball)
	e.desire(it)
	e.artifact(art1, tarball)
	if got := e.cycle()["demo-app"]; got.status() != statusInSync {
		t.Fatalf("report %v", got)
	}
	_ = (wl.Stops{Store: e.d.State}).Set("demo-app", wl.Stop{All: true})
	creds := credstore.Store{Root: e.d.Paths.AppCredentialsDir()}.Dir("demo-app")
	_ = os.MkdirAll(creds, 0o700)

	reply, err := e.uninstaller().Uninstall(context.Background(), "demo-app", 4, true)
	if err != nil || reply.Containers != 1 {
		t.Fatalf("reply %+v, err %v", reply, err)
	}
	var req helper.WorkloadUninstallRequest
	e.host.last(t, "workload.uninstall", &req)
	if req.Kind != "docker" || req.Name != "demo-app" || req.Key != "demo-app" || !req.DeleteData {
		t.Errorf("request %+v", req)
	}
	if all, _ := InstalledWorkloads(e.d.State); len(all) != 0 {
		t.Errorf("still recorded: %v", all)
	}
	if (wl.Stops{Store: e.d.State}).Get("demo-app").Any() {
		t.Error("stop record kept")
	}
	for _, p := range []string{creds, filepath.Join(e.d.Paths.ArtifactsDir, art1)} {
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Errorf("%s kept (%v)", p, err)
		}
	}

	// A list fetched before the uninstall (revision 3, even 4) must not bring it back.
	runs := e.host.count("docker.run")
	// It reports why, with the revision: the server drops it if it moved past
	// that order, and shows it if it still waits for it (not stuck at pending).
	if got := e.cycle()["demo-app"]; got.status() != statusFailed || toInt(got["revision"]) != 3 ||
		got.health() != "unknown" || !strings.Contains(got.lastError(), "Deploy it again") {
		t.Errorf("reported %v", got)
	}
	it["revision"] = 4
	e.desire(it)
	e.cycle()
	if e.host.count("docker.run") != runs {
		t.Fatal("reinstalled from an old list")
	}
	// A new deploy has a newer revision.
	it["revision"] = 5
	e.desire(it)
	if got := e.cycle()["demo-app"]; got.status() != statusInSync || e.host.count("docker.run") != runs+1 {
		t.Fatalf("new deploy: %v", got)
	}
}

func TestUninstallOfAnUnknownWorkloadIsDone(t *testing.T) {
	e := newEnv(t)
	if _, err := e.uninstaller().Uninstall(context.Background(), "nothing-here", 2, false); err != nil {
		t.Fatal(err)
	}
	if e.host.count("workload.uninstall") != 0 {
		t.Error("asked the helper to remove what was never installed")
	}
	if !covered(t, e, "nothing-here", 2) {
		t.Error("revision not recorded")
	}
}

func TestAFailedUninstallStillBlocksTheOldList(t *testing.T) {
	e := newEnv(t)
	e.desire(dockerItem(rel1, "1", 1, map[string]any{"image": "nginx:1"}))
	e.cycle()
	e.host.fail["workload.uninstall"] = os.ErrPermission
	if _, err := e.uninstaller().Uninstall(context.Background(), "demo-app", 2, false); err == nil {
		t.Fatal("no error")
	}
	if all, _ := InstalledWorkloads(e.d.State); len(all) != 1 {
		t.Error("forgot a workload that is still there")
	}
	if !covered(t, e, "demo-app", 1) {
		t.Error("the old revision may come back")
	}
}

func TestAnOlderUninstallLeavesANewerDeployInPlace(t *testing.T) {
	e := newEnv(t)
	// The uninstall was ordered at revision 3; a newer deploy (revision 5) reached the device first.
	e.desire(dockerItem(rel2, "2.0", 5, map[string]any{"image": "demo:2"}))
	e.cycle()
	reply, err := e.uninstaller().Uninstall(context.Background(), "demo-app", 3, true)
	if err != nil || len(reply.Kept) != 1 {
		t.Fatalf("reply %+v, err %v", reply, err)
	}
	if e.host.count("workload.uninstall") != 0 {
		t.Error("removed the newer deploy")
	}
	if all, _ := InstalledWorkloads(e.d.State); len(all) != 1 {
		t.Error("forgot the newer deploy")
	}
}

func TestARollbackDoesNotRestoreWhatAnUninstallEnded(t *testing.T) {
	gate := map[string]any{"timeout_seconds": 4, "stable_seconds": 0, "http_url": "http://127.0.0.1:8080/health"}
	e := newEnv(t)
	e.desire(dockerItem(rel1, "1.0", 1, map[string]any{"image": "demo:1", "health_check": gate}))
	e.cycle()
	// An uninstall ended revision 1 after this cycle read the applied record.
	if err := (uninstalled{e.d.State}).record("demo-app", 1); err != nil {
		t.Fatal(err)
	}
	e.m.probe = func(context.Context, string) string { return "http://127.0.0.1:8080/health answered HTTP 503" }
	e.desire(dockerItem(rel2, "2.0", 2, map[string]any{"image": "demo:2", "health_check": gate}))
	got := e.cycle()["demo-app"]
	if got.status() != statusFailed {
		t.Fatalf("report %v", got)
	}
	if e.host.containers["demo-app"] == "demo:1" {
		t.Error("restored the uninstalled release")
	}
}

func covered(t *testing.T, e *env, key string, revision int) bool {
	t.Helper()
	ok, err := (uninstalled{e.d.State}).covers(key, revision)
	if err != nil {
		t.Fatal(err)
	}
	return ok
}

func TestAnUnreadableUninstallRecordInstallsNothing(t *testing.T) {
	e := newEnv(t)
	// A directory where the file should be: reading fails, but not as missing or damaged.
	if err := os.Mkdir(filepath.Join(e.d.State.Dir(), uninstalledFile), 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := (uninstalled{e.d.State}).covers("demo-app", 1); err == nil {
		t.Fatal("an unreadable record read as empty")
	}
	if err := (uninstalled{e.d.State}).record("demo-app", 1); err == nil {
		t.Fatal("recorded over a file it could not read")
	}
	e.desire(dockerItem(rel1, "1", 1, map[string]any{"image": "nginx:1"}))
	e.cycle()
	if e.host.count("docker.run") != 0 {
		t.Error("installed while the uninstall record could not be read")
	}
}

func TestRemoveKeepsASaveMadeSinceTheLoad(t *testing.T) {
	e := newEnv(t)
	applied := appliedState{store: e.d.State}
	if err := applied.save(record{key: "a", release: "r1", revision: 1}); err != nil {
		t.Fatal(err)
	}
	stale, err := applied.load() // an uninstall's load
	if err != nil {
		t.Fatal(err)
	}
	if err := applied.save(record{key: "b", release: "r2", revision: 1}); err != nil {
		t.Fatal(err)
	}
	left, err := applied.remove("a")
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := left["b"]; !ok || len(stale) != 1 {
		t.Errorf("left %v", left)
	}
	if all, _ := applied.load(); len(all) != 1 || all["b"].Revision != 1 {
		t.Errorf("file %v", all)
	}
}
