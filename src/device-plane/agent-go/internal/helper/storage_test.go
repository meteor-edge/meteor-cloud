package helper

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/localrpc"
)

func TestLogCapsGrowWithTheDisk(t *testing.T) {
	for total, want := range map[uint64]string{14 * gib: "100M", 32 * gib: "200M", 512 * gib: "500M"} {
		if got := capsFor(total).journal; got != want {
			t.Errorf("journal on %d GiB = %s, want %s", total/gib, got, want)
		}
	}
}

func TestContainersRunWithCappedLogs(t *testing.T) {
	h, calls, answers := manageHost(t)
	jsonFile := "json-file " + t.TempDir()
	answers["docker info"] = jsonFile
	if _, err := call(t, h, "docker.run", DockerRunRequest{Name: "web", Image: "nginx:1"}); err != nil {
		t.Fatal(err)
	}
	if got := last(calls); !strings.Contains(got, "--log-driver local --log-opt max-size=") || !strings.HasSuffix(got, "nginx:1") {
		t.Errorf("ran %s", got)
	}

	// The operator's own choice stays.
	h.DockerConf = filepath.Join(t.TempDir(), "daemon.json")
	for info, conf := range map[string]string{"journald /var/lib/docker": `{}`, jsonFile: `{"log-opts": {"max-size": "1m"}}`} {
		answers["docker info"] = info
		if err := os.WriteFile(h.DockerConf, []byte(conf), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := call(t, h, "docker.run", DockerRunRequest{Name: "web", Image: "nginx:1"}); err != nil {
			t.Fatal(err)
		}
		if got := last(calls); strings.Contains(got, "--log-driver") {
			t.Errorf("%s, %s: ran %s", info, conf, got)
		}
	}
}

func TestComposeCapsOnlyServicesWithoutLogging(t *testing.T) {
	h, _, answers := manageHost(t)
	answers["docker info"] = "json-file " + t.TempDir()
	answers["config --format json"] = `{"services":{"web":{"image":"nginx"},"db":{"image":"pg","logging":{"driver":"none"}}}}`
	var written map[string]any
	run := h.Run
	h.Run = func(ctx context.Context, name string, args ...string) ([]byte, error) {
		if data, err := os.ReadFile(args[len(args)-4]); err == nil { // -f FILE up -d --remove-orphans
			_ = json.Unmarshal(data, &written)
		}
		return run(ctx, name, args...)
	}
	file := touch(t, filepath.Join(h.ComposeDir, "shop", "compose.yaml"))
	if _, err := call(t, h, "compose.up", ComposeRequest{Project: "shop", File: file}); err != nil {
		t.Fatal(err)
	}
	services, _ := written["services"].(map[string]any)
	if _, ok := services["web"]; !ok || len(services) != 1 {
		t.Errorf("capped services = %v, want only web", services)
	}
	if left, _ := os.ReadDir(h.TempDir); len(left) != 0 {
		t.Errorf("left %v behind", left)
	}
}

func TestCapJournalRestartsItOnlyOnce(t *testing.T) {
	h, calls, _ := manageHost(t)
	h.JournalConfDir = filepath.Join(t.TempDir(), "journald.conf.d")
	for range 2 {
		if _, err := call(t, h, "storage.cap_journal", nil); err != nil {
			t.Fatal(err)
		}
	}
	conf, err := os.ReadFile(filepath.Join(h.JournalConfDir, journalConf))
	if err != nil || !strings.Contains(string(conf), "SystemMaxUse=") || !strings.Contains(string(conf), "MaxRetentionSec=14day") {
		t.Errorf("drop-in %q, %v", conf, err)
	}
	if len(*calls) != 1 || last(calls) != "systemctl try-restart systemd-journald.service" {
		t.Errorf("ran %v", *calls)
	}
}

func TestTheOperatorsJournalLimitsStay(t *testing.T) {
	h, calls, _ := manageHost(t)
	h.JournalConfDir = filepath.Join(t.TempDir(), "journald.conf.d")
	main := strings.TrimSuffix(h.JournalConfDir, ".d")
	if err := os.WriteFile(main, []byte("[Journal]\n#MaxRetentionSec=0\nSystemMaxUse=2G\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "storage.cap_journal", nil); err != nil || len(*calls) != 0 {
		t.Errorf("ran %v, %v", *calls, err)
	}

	// Limits that came after ours replace them.
	if err := os.Mkdir(h.JournalConfDir, 0o700); err != nil {
		t.Fatal(err)
	}
	ours := touch(t, filepath.Join(h.JournalConfDir, journalConf))
	if _, err := call(t, h, "storage.cap_journal", nil); err != nil || len(*calls) != 1 {
		t.Errorf("ran %v, %v", *calls, err)
	}
	if _, err := os.Stat(ours); !os.IsNotExist(err) {
		t.Errorf("our drop-in is still there: %v", err)
	}
}

func TestImageRemoveKeepsWhatIsInUse(t *testing.T) {
	h, _, answers := manageHost(t)
	used, unused := "sha256:"+strings.Repeat("a", 64), "sha256:"+strings.Repeat("b", 64)
	answers["ancestor="+used] = "0123\n"
	raw, err := call(t, h, "image.remove", ImageRemoveRequest{Images: []string{used, unused}})
	if err != nil || string(raw) != `{"kept":["`+used+`"]}` {
		t.Errorf("reply %s, %v", raw, err)
	}
	for _, bad := range []string{"nginx", "--all", "sha256:abc"} {
		if _, err := call(t, h, "image.remove", ImageRemoveRequest{Images: []string{bad}}); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
			t.Errorf("%q: %v", bad, err)
		}
	}
}

func TestAnImageThatIsGoneIsNotKept(t *testing.T) {
	h, _, _ := manageHost(t)
	h.Run = func(context.Context, string, ...string) ([]byte, error) {
		return []byte("Error response from daemon: No such image: sha256:bb"), errors.New("exit status 1")
	}
	if why := h.removeImage(context.Background(), "sha256:bb"); why != "" {
		t.Errorf("kept: %s", why)
	}
}

func TestStorageDisk(t *testing.T) {
	h, _, answers := manageHost(t)
	dir := t.TempDir()
	for info, want := range map[string]string{"json-file " + dir: dir, "json-file /nowhere/docker": "/"} {
		answers["docker info"] = info
		raw, err := call(t, h, "storage.disk", nil)
		var got StorageDisk
		if err != nil || json.Unmarshal(raw, &got) != nil || got.Path != want || got.Total == 0 {
			t.Errorf("%s: %s, %v", info, raw, err)
		}
	}
}

func TestStorageCleanRemovesImagesOnlyWhenAsked(t *testing.T) {
	h, calls, answers := manageHost(t)
	const info, journal = "docker info --format {{.LoggingDriver}} {{.DockerRootDir}}", "journalctl --rotate --vacuum-size=50M"
	for _, c := range []struct {
		docker string
		images bool
		want   []string
	}{
		{"", true, []string{info, journal}},
		{"local /var/lib/docker", false, []string{info, journal, "docker builder prune -f"}},
		{"local /var/lib/docker", true, []string{info, journal, "docker image prune -a -f", "docker builder prune -f -a"}},
		{"down", false, []string{info, journal, "docker builder prune -f"}},
	} {
		h.DockerSocket = filepath.Join(t.TempDir(), "docker.sock")
		if c.docker == "down" {
			touch(t, h.DockerSocket)
			c.docker = ""
		}
		answers["docker info"], *calls = c.docker, nil
		if _, err := call(t, h, "storage.clean", StorageCleanRequest{Images: c.images}); err != nil {
			t.Fatal(err)
		}
		var ran []string
		for _, line := range *calls {
			ran = append(ran, strings.Join(line, " "))
		}
		if !slices.Equal(ran, c.want) {
			t.Errorf("%+v: ran %q", c, ran)
		}
	}
}

func TestStorageUsageAndContainerLogs(t *testing.T) {
	h, _, answers := manageHost(t)
	docker := t.TempDir()
	id := strings.Repeat("a", 64)
	log := filepath.Join(docker, "containers", id, "local-logs", "container.log")
	if err := os.MkdirAll(filepath.Dir(log), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(log, make([]byte, 64<<10), 0o600); err != nil {
		t.Fatal(err)
	}
	answers["docker info"] = "json-file " + docker
	answers["system df --format"] = `{"Type":"Images","Size":"2GB"}` + "\n" + `{"Type":"Local Volumes","Size":"1MB"}`

	raw, err := call(t, h, "storage.usage", nil)
	var usage map[string]int64
	if err != nil || json.Unmarshal(raw, &usage) != nil {
		t.Fatalf("%s, %v", raw, err)
	}
	if usage["storage_images_bytes"] != 2e9 || usage["storage_volumes_bytes"] != 1e6 || usage["storage_container_logs_bytes"] < 64<<10 {
		t.Errorf("usage = %v", usage)
	}
	if _, ok := usage["storage_build_cache_bytes"]; ok {
		t.Error("reported a build cache Docker did not mention")
	}

	raw, err = call(t, h, "docker.disk", DockerDiskRequest{Containers: []string{id}})
	var d DockerDisk
	if err != nil || json.Unmarshal(raw, &d) != nil || d.Logs[id] < 64<<10 {
		t.Errorf("docker.disk = %s, %v", raw, err)
	}
}
