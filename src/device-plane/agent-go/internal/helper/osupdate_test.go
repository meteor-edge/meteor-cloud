package helper

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/localrpc"
	"meteorcloud/meteorcli/internal/osengine"
)

// osHost is a Host with an A/B image and a systemd-run that answers like
// `meteorcli os exec`.
type osHost struct {
	h      Host
	args   []string
	stdin  []byte
	answer string
}

func newOSHost(t *testing.T, engine string) *osHost {
	t.Helper()
	root := t.TempDir()
	img := filepath.Join(root, osengine.ImageFile)
	if err := os.MkdirAll(filepath.Dir(img), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(img, []byte(fmt.Sprintf(`{"engine":%q,"artifact_name":"os-1"}`, engine)), 0o644); err != nil {
		t.Fatal(err)
	}
	o := &osHost{answer: "engine log line\n" + `{"ok":true,"state":{"engine":"` + engine + `","booted":"os-1","pending":false,"caps":{"explicit_commit":true,"persistent_rollback":true,"sources":["file"]}}}` + "\n"}
	o.h = Host{OSRoot: root, ArtifactsDir: t.TempDir(), UpdaterBin: "/usr/local/bin/meteorcli",
		RunInput: func(_ context.Context, stdin []byte, name string, args ...string) ([]byte, error) {
			o.args = append([]string{name}, args...)
			o.stdin = stdin
			return []byte(o.answer), nil
		}}
	return o
}

func TestOSStateRunsTheEngineInATransientUnit(t *testing.T) {
	o := newOSHost(t, osengine.Mender)
	out, err := call(t, o.h, "os.state", OSRequest{Engine: osengine.Mender})
	if err != nil {
		t.Fatal(err)
	}
	var resp osengine.Response
	if err := json.Unmarshal(out, &resp); err != nil || !resp.OK || resp.State == nil || resp.State.Booted != "os-1" {
		t.Fatalf("os.state = %s, %v", out, err)
	}
	if len(o.args) < 5 {
		t.Fatalf("the engine did not run in a unit: args %v", o.args)
	}
	if o.args[0] != "systemd-run" || !slices.Contains(o.args, "--unit=meteorcli-os-state") || !slices.Contains(o.args, "--wait") {
		t.Errorf("ran %v", o.args)
	}
	if !slices.Equal(o.args[len(o.args)-4:], []string{"--", "/usr/local/bin/meteorcli", "os", "exec"}) {
		t.Errorf("command = %v", o.args)
	}
	var req osengine.Request
	if err := json.Unmarshal(o.stdin, &req); err != nil || req.Op != osengine.OpState {
		t.Errorf("stdin = %s", o.stdin)
	}
}

func TestOSInstallFile(t *testing.T) {
	o := newOSHost(t, osengine.Mender)
	sum := strings.Repeat("a", 64)
	if err := os.WriteFile(filepath.Join(o.h.ArtifactsDir, "a1"), []byte("x"), 0o640); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, o.h, "os.install", OSRequest{Engine: osengine.Mender, ArtifactID: "a1", SHA256: sum}); err != nil {
		t.Fatal(err)
	}
	var req osengine.Request
	_ = json.Unmarshal(o.stdin, &req)
	if req.Op != osengine.OpInstall || req.Source.File != filepath.Join(o.h.ArtifactsDir, "a1") || req.Source.SHA256 != sum {
		t.Errorf("request = %+v", req)
	}
	if !slices.Contains(o.args, "--unit=meteorcli-os-install") || !slices.Contains(o.args, "--property=RuntimeMaxSec=4500") {
		t.Errorf("ran %v", o.args)
	}
}

func TestOSInstallWhileAnInstallRuns(t *testing.T) {
	o := newOSHost(t, osengine.Mender)
	if err := os.WriteFile(filepath.Join(o.h.ArtifactsDir, "a1"), []byte("x"), 0o640); err != nil {
		t.Fatal(err)
	}
	unit := "active\n"
	o.h.Run = func(_ context.Context, name string, args ...string) ([]byte, error) {
		if name == "systemctl" && slices.Equal(args, []string{"is-active", "meteorcli-os-install.service"}) {
			return []byte(unit), nil
		}
		return nil, nil
	}
	req := OSRequest{Engine: osengine.Mender, ArtifactID: "a1", SHA256: strings.Repeat("a", 64)}
	_, err := call(t, o.h, "os.install", req)
	if localrpc.CodeOf(err) != localrpc.CodeRunning || o.args != nil {
		t.Fatalf("second install while one runs: %v, ran %v", err, o.args)
	}
	unit = "inactive\n"
	if _, err := call(t, o.h, "os.install", req); err != nil || o.args == nil {
		t.Fatalf("install after the unit ended: %v, ran %v", err, o.args)
	}
}

func TestOSInstallRefusals(t *testing.T) {
	o := newOSHost(t, osengine.Mender)
	sum := strings.Repeat("a", 64)
	_ = os.WriteFile(filepath.Join(o.h.ArtifactsDir, "a1"), []byte("x"), 0o640)
	_ = os.Symlink("/etc/shadow", filepath.Join(o.h.ArtifactsDir, "link"))
	ref := "r.example/os@sha256:" + strings.Repeat("b", 64)
	cases := map[string]OSRequest{
		"another engine": {Engine: osengine.Kairos, ArtifactID: "a1", SHA256: sum},
		"path as id":     {Engine: osengine.Mender, ArtifactID: "../../etc/shadow", SHA256: sum},
		"symlink":        {Engine: osengine.Mender, ArtifactID: "link", SHA256: sum},
		"missing file":   {Engine: osengine.Mender, ArtifactID: "nope", SHA256: sum},
		"no checksum":    {Engine: osengine.Mender, ArtifactID: "a1"},
		"upper-case sum": {Engine: osengine.Mender, ArtifactID: "a1", SHA256: strings.ToUpper(sum)},
		"both sources":   {Engine: osengine.Mender, ArtifactID: "a1", SHA256: sum, OCIRef: ref},
		"tag not digest": {Engine: osengine.Mender, OCIRef: "r.example/os:latest"},
		"nothing":        {Engine: osengine.Mender},
	}
	for name, req := range cases {
		o.args = nil
		if _, err := call(t, o.h, "os.install", req); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
			t.Errorf("%s: err = %v", name, err)
		}
		if o.args != nil {
			t.Errorf("%s: ran %v", name, o.args)
		}
	}
	if _, err := call(t, o.h, "os.commit", OSRequest{Engine: osengine.Mender, ArtifactID: "a1"}); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Errorf("commit with an image: %v", err)
	}
	if _, err := call(t, o.h, "os.state", map[string]any{"engine": "mender", "path": "/x"}); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Errorf("unknown field: %v", err)
	}
}

func TestOSInstallOCIKeepsTheSecretOffTheCommandLine(t *testing.T) {
	o := newOSHost(t, osengine.Kairos)
	ref := "registry.example/acme/os@sha256:" + strings.Repeat("c", 64)
	req := OSRequest{Engine: osengine.Kairos, OCIRef: ref, Username: "device", Password: "s3cret"}
	if _, err := call(t, o.h, "os.install", req); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(strings.Join(o.args, " "), "s3cret") {
		t.Error("password on the command line")
	}
	var got osengine.Request
	_ = json.Unmarshal(o.stdin, &got)
	if got.Source.OCIRef != ref || got.Source.Password != "s3cret" {
		t.Errorf("stdin request = %+v", got)
	}
	raw, _ := json.Marshal(req)
	if strings.Contains(fmt.Sprint(auditOS(raw)), "s3cret") {
		t.Error("password in the audit line")
	}
}

func TestOSWithoutImage(t *testing.T) {
	h := Host{OSRoot: t.TempDir()}
	if _, err := call(t, h, "os.state", OSRequest{}); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Errorf("stock device: %v", err)
	}
}

func TestParseOSResponse(t *testing.T) {
	if _, err := parseOSResponse([]byte("Failed to start transient service unit: Unit meteorcli-os-install.service already exists.")); err == nil {
		t.Error("no JSON accepted")
	}
	r, err := parseOSResponse([]byte(`{"ok":false,"error":"mender-update install: exit 1"}` + "\nlater noise\n"))
	if err != nil || r.OK || r.Error == "" {
		t.Errorf("parse = %+v, %v", r, err)
	}
}
