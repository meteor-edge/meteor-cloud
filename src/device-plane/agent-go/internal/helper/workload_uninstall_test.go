package helper

import (
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/localrpc"
)

func uninstall(kind, key, name string, deleteData bool) WorkloadUninstallRequest {
	return WorkloadUninstallRequest{WorkloadRequest: WorkloadRequest{Kind: kind, Key: key, Name: name}, DeleteData: deleteData}
}

func ran(calls *[][]string) []string {
	var out []string
	for _, c := range *calls {
		out = append(out, strings.Join(c, " "))
	}
	return out
}

func uninstallReply(t *testing.T, raw json.RawMessage) WorkloadUninstallReply {
	t.Helper()
	var r WorkloadUninstallReply
	if err := json.Unmarshal(raw, &r); err != nil {
		t.Fatal(err)
	}
	return r
}

const shopContainer = `{"name":"/shop","image_id":"sha256:img1","mounts":[` +
	`{"type":"volume","name":"shopdata","destination":"/data"},{"type":"bind","source":"/srv","destination":"/srv"}]}`

func TestWorkloadUninstallDocker(t *testing.T) {
	h, calls, answers := manageHost(t)
	// Nothing carries the label: nothing to remove, and that is not an error.
	raw, err := call(t, h, "workload.uninstall", uninstall("docker", "shop", "shop", true))
	if err != nil || uninstallReply(t, raw).Containers != 0 {
		t.Fatalf("raw %s, err %v", raw, err)
	}
	for _, c := range ran(calls) {
		if strings.Contains(c, " rm ") {
			t.Fatalf("removed something: %v", ran(calls))
		}
	}

	answers["label=meteorcloud.workload=shop"] = "c1\n"
	answers["container inspect"] = shopContainer
	*calls = nil
	raw, err = call(t, h, "workload.uninstall", uninstall("docker", "shop", "shop", true))
	if err != nil {
		t.Fatal(err)
	}
	got := ran(calls)
	for _, want := range []string{"docker rm -f -v c1", "docker image rm -f --no-prune sha256:img1", "docker volume rm shopdata"} {
		if !slices.Contains(got, want) {
			t.Errorf("did not run %q: %v", want, got)
		}
	}
	r := uninstallReply(t, raw)
	if r.Containers != 1 || !slices.Equal(r.Images, []string{"sha256:img1"}) || !slices.Equal(r.Volumes, []string{"shopdata"}) {
		t.Errorf("reply %+v", r)
	}

	// Without delete_data the volumes stay; an image another container runs stays too.
	answers["ancestor=sha256:img1"] = "other\n"
	*calls = nil
	raw, err = call(t, h, "workload.uninstall", uninstall("docker", "shop", "shop", false))
	if err != nil {
		t.Fatal(err)
	}
	got = ran(calls)
	if !slices.Contains(got, "docker rm -f c1") {
		t.Errorf("ran %v", got)
	}
	for _, c := range got {
		if strings.Contains(c, "volume rm") || strings.Contains(c, "image rm") {
			t.Errorf("ran %s", c)
		}
	}
	if r := uninstallReply(t, raw); len(r.Kept) != 1 || !strings.Contains(r.Kept[0], "another container uses it") {
		t.Errorf("reply %+v", r)
	}
}

func TestWorkloadUninstallKeepsAVolumeAnotherContainerMounts(t *testing.T) {
	h, calls, answers := manageHost(t)
	answers["label=meteorcloud.workload=shop"] = "c1\n"
	answers["container inspect"] = shopContainer
	answers["volume=shopdata"] = "c9\n"
	raw, err := call(t, h, "workload.uninstall", uninstall("docker", "shop", "shop", true))
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range ran(calls) {
		if strings.Contains(c, "volume rm") {
			t.Errorf("ran %s", c)
		}
	}
	if r := uninstallReply(t, raw); !slices.Contains(r.Kept, "volume shopdata: another container mounts it") {
		t.Errorf("reply %+v", r)
	}
}

func TestWorkloadUninstallCompose(t *testing.T) {
	h, calls, answers := manageHost(t)
	real, _ := filepath.EvalSymlinks(h.ComposeDir)
	ours := "--no-trunc --filter label=com.docker.compose.project=shop --format"
	project := "--no-trunc --filter label=com.docker.compose.project=shop"
	dir := filepath.Join(h.ComposeDir, "shop")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	touch(t, filepath.Join(dir, ".env.meteorcloud"))

	// Ours and someone else's containers in one project: refused, nothing removed.
	// a1 runs from a stack bundle's release directory (releases/<id>).
	answers[ours] = "a1\t" + filepath.Join(real, "shop", "releases", "a998e124a2fe0c2d") + "\nforeign\t/srv/shop\n"
	answers[project] = "a1\nforeign\n"
	if _, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", true)); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Fatalf("mixed project: err = %v", err)
	}
	if _, err := os.Stat(dir); err != nil {
		t.Fatal("removed the directory of a refused project")
	}

	answers[project] = "a1\n"
	answers[ours] = "a1\t" + filepath.Join(real, "shop", "releases", "a998e124a2fe0c2d") + "\n"
	answers["container inspect"] = shopContainer
	*calls = nil
	if _, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", true)); err != nil {
		t.Fatal(err)
	}
	if got := ran(calls); !slices.Contains(got, "docker compose -p shop down --remove-orphans --volumes") ||
		!slices.Contains(got, "docker image rm -f --no-prune sha256:img1") {
		t.Errorf("ran %v", got)
	}
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Errorf("project directory kept: %v", err)
	}
	// Run again: everything is gone already.
	answers[ours], answers[project] = "", ""
	if _, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", true)); err != nil {
		t.Fatal(err)
	}
}

func TestWorkloadUninstallComposeFindsVolumesWithoutContainers(t *testing.T) {
	h, calls, answers := manageHost(t)
	dir := filepath.Join(h.ComposeDir, "shop")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	// The containers are gone (an earlier attempt); the volumes are not.
	answers["volume ls -q --filter label=com.docker.compose.project=shop"] = "shop_db\nshop_cache\n"
	answers["volume=shop_cache"] = "someone\n"
	raw, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", true))
	if err != nil {
		t.Fatal(err)
	}
	got := ran(calls)
	if !slices.Contains(got, "docker volume rm shop_db") || slices.Contains(got, "docker volume rm shop_cache") {
		t.Errorf("ran %v", got)
	}
	if r := uninstallReply(t, raw); !slices.Equal(r.Volumes, []string{"shop_db"}) || len(r.Kept) != 1 {
		t.Errorf("reply %+v", r)
	}

	// Without delete_data, or once the project's directory is gone, volumes are not looked for.
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	*calls = nil
	if _, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", false)); err != nil {
		t.Fatal(err)
	}
	*calls = nil
	if _, err := call(t, h, "workload.uninstall", uninstall("docker_compose", "shop", "shop", true)); err != nil {
		t.Fatal(err)
	}
	for _, c := range ran(calls) {
		if strings.Contains(c, "volume") {
			t.Errorf("looked for volumes without the project's directory: %v", ran(calls))
		}
	}
}

func TestWorkloadUninstallUnit(t *testing.T) {
	h, calls, _ := manageHost(t)
	_ = os.MkdirAll(h.UnitDir, 0o755)
	touch(t, filepath.Join(h.UnitDir, "mine.service"))
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "mine.service", "mine.service", false)); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Fatalf("foreign unit: err = %v", err)
	}
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "gone.service", "gone.service", false)); err != nil {
		t.Fatalf("absent unit: %v", err)
	}
	if len(*calls) != 0 {
		t.Fatalf("ran %v", ran(calls))
	}
	if _, err := call(t, h, "systemd.install_unit", InstallUnitRequest{Name: "demo.service", Content: "[Service]\nExecStart=/bin/true\n"}); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", false)); err != nil {
		t.Fatal(err)
	}
	if got := ran(calls); !slices.Contains(got, "systemctl disable --now -- demo.service") {
		t.Errorf("ran %v", got)
	}
	if _, err := os.Stat(filepath.Join(h.UnitDir, "demo.service")); !os.IsNotExist(err) {
		t.Errorf("unit file kept: %v", err)
	}
	if h.ownsUnit("demo.service") {
		t.Error("still recorded")
	}
}

func TestWorkloadUninstallRejectsBadNames(t *testing.T) {
	h, calls, _ := manageHost(t)
	for _, r := range []WorkloadUninstallRequest{
		uninstall("docker_compose", "a", "../a", true), uninstall("docker_compose", "a", "-x", true),
		uninstall("systemd", "a", "meteorcli.service", false), uninstall("docker", "", "a", false), uninstall("host", "a", "a", false),
	} {
		if _, err := call(t, h, "workload.uninstall", r); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
			t.Errorf("%+v: err = %v", r, err)
		}
	}
	if len(*calls) != 0 {
		t.Fatalf("ran %v", ran(calls))
	}
}

func TestWorkloadUninstallUnitThatCannotBeReadIsNotDone(t *testing.T) {
	h, calls, _ := manageHost(t)
	// Lstat fails with ENOTDIR, not ENOENT: the unit may still be there and running.
	_ = os.MkdirAll(filepath.Dir(h.UnitDir), 0o755)
	touch(t, h.UnitDir)
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", false)); err == nil {
		t.Fatal("reported an unreadable unit as uninstalled")
	}
	if len(*calls) != 0 {
		t.Fatalf("ran %v", ran(calls))
	}
}
