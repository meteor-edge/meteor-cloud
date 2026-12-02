package deploy

import (
	"context"
	"os"
	"path/filepath"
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
	if got, ok := e.cycle()["demo-app"]; ok {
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
	if !(uninstalled{e.d.State}).covers("nothing-here", 2) {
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
	if !(uninstalled{e.d.State}).covers("demo-app", 1) {
		t.Error("the old revision may come back")
	}
}
