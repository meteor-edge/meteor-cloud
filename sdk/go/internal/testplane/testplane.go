// Package testplane runs the real MeteorCloud data plane (in-memory storage and
// bus) for the SDK's integration tests, with a policy file the test controls.
//
// The binary comes from METEORCLOUD_DATAPLANE_BIN, or is built once from
// src/data-plane/go. Tests skip when METEORCLOUD_SKIP_INTEGRATION is set.
package testplane

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sync"
	"testing"
	"time"
)

// Org is the organization every test application belongs to.
const Org = "11111111-1111-1111-1111-111111111111"

// Permissions of a test application.
type Permissions struct {
	Publish         []string `json:"publish"`
	Subscribe       []string `json:"subscribe"`
	Read            []string `json:"read"`
	ReceiveCommands bool     `json:"receive_commands"`
	SendCommands    []string `json:"send_commands"`
}

var (
	buildOnce sync.Once
	binary    string
	buildErr  error
)

func dataplaneBinary() (string, error) {
	buildOnce.Do(func() {
		if bin := os.Getenv("METEORCLOUD_DATAPLANE_BIN"); bin != "" {
			binary = bin
			return
		}
		_, file, _, _ := runtime.Caller(0)
		src := filepath.Join(filepath.Dir(file), "..", "..", "..", "..", "src", "data-plane", "go")
		dir, err := os.MkdirTemp("", "meteorcloud-dataplane-")
		if err != nil {
			buildErr = err
			return
		}
		binary = filepath.Join(dir, "dataplane")
		cmd := exec.Command("go", "build", "-o", binary, "./cmd/dataplane")
		cmd.Dir = src
		if out, err := cmd.CombinedOutput(); err != nil {
			buildErr = fmt.Errorf("build data plane: %v: %s", err, out)
		}
	})
	return binary, buildErr
}

// Plane is a running data plane.
type Plane struct {
	t        *testing.T
	Endpoint string
	dir      string
	mu       sync.Mutex
	apps     map[string]map[string]any
	creds    []map[string]any
	n        int
	cmd      *exec.Cmd
	exited   chan struct{}
}

// Start builds (once) and starts a data plane. It stops when the test ends.
func Start(t *testing.T) *Plane {
	t.Helper()
	if os.Getenv("METEORCLOUD_SKIP_INTEGRATION") != "" {
		t.Skip("METEORCLOUD_SKIP_INTEGRATION is set")
	}
	bin, err := dataplaneBinary()
	if err != nil {
		t.Fatal(err)
	}
	p := &Plane{t: t, dir: t.TempDir(), apps: map[string]map[string]any{}}
	p.write()
	port, ops := freePort(t), freePort(t)
	p.Endpoint = fmt.Sprintf("http://127.0.0.1:%d", port)
	logf, err := os.Create(filepath.Join(p.dir, "dataplane.log"))
	if err != nil {
		t.Fatal(err)
	}
	p.cmd = exec.Command(bin)
	p.cmd.Env = []string{
		"PATH=" + os.Getenv("PATH"),
		fmt.Sprintf("DATAPLANE_HTTP_ADDR=127.0.0.1:%d", port),
		fmt.Sprintf("DATAPLANE_OPS_ADDR=127.0.0.1:%d", ops),
		"DATAPLANE_STORAGE=memory", "DATAPLANE_BUS=memory",
		"DATAPLANE_POLICY_FILE=" + filepath.Join(p.dir, "policy.json"),
		"DATAPLANE_POLICY_INTERVAL=150ms", "DATAPLANE_COMMAND_ACK_TIMEOUT=400ms",
		"DATAPLANE_LIFECYCLE_EVENTS=false", "LOG_LEVEL=warn",
	}
	p.cmd.Stdout, p.cmd.Stderr = logf, logf
	if err := p.cmd.Start(); err != nil {
		t.Fatal(err)
	}
	p.exited = make(chan struct{})
	go func() { _ = p.cmd.Wait(); logf.Close(); close(p.exited) }()
	t.Cleanup(p.stop)
	deadline := time.Now().Add(15 * time.Second)
	for {
		resp, err := http.Get(p.Endpoint + "/healthz")
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == 200 {
				break
			}
		}
		if time.Now().After(deadline) {
			raw, _ := os.ReadFile(filepath.Join(p.dir, "dataplane.log"))
			t.Fatalf("data plane did not start: %s", raw)
		}
		time.Sleep(50 * time.Millisecond)
	}
	return p
}

func (p *Plane) stop() {
	_ = p.cmd.Process.Signal(os.Interrupt)
	select {
	case <-p.exited:
	case <-time.After(5 * time.Second):
		_ = p.cmd.Process.Kill()
		<-p.exited
	}
	if p.t.Failed() {
		raw, _ := os.ReadFile(filepath.Join(p.dir, "dataplane.log"))
		p.t.Logf("data plane log:\n%s", raw)
	}
}

// AddApp adds an application to the policy.
func (p *Plane) AddApp(slug string, perms Permissions) {
	p.mu.Lock()
	p.n++
	for _, l := range []*[]string{&perms.Publish, &perms.Subscribe, &perms.Read, &perms.SendCommands} {
		if *l == nil {
			*l = []string{}
		}
	}
	p.apps[slug] = map[string]any{"id": fmt.Sprintf("aaaaaaaa-0000-0000-0000-%012d", p.n), "organization_id": Org,
		"slug": slug, "permissions": perms}
	p.mu.Unlock()
	p.apply()
}

// Token issues a credential for the application, optionally for one device.
func (p *Plane) Token(slug, deviceID string) string {
	p.mu.Lock()
	p.n++
	token := fmt.Sprintf("mca_test_%s_%d", slug, p.n)
	sum := sha256.Sum256([]byte(token))
	var device any
	if deviceID != "" {
		device = deviceID
	}
	p.creds = append(p.creds, map[string]any{"id": fmt.Sprintf("cccccccc-0000-0000-0000-%012d", p.n),
		"organization_id": Org, "application_id": p.apps[slug]["id"], "device_id": device, "environment": "test",
		"token_hash": hex.EncodeToString(sum[:]), "expires_at": time.Now().Add(time.Hour).UTC().Format(time.RFC3339)})
	p.mu.Unlock()
	p.apply()
	return token
}

// Revoke removes the credential of token.
func (p *Plane) Revoke(token string) {
	sum := sha256.Sum256([]byte(token))
	hash := hex.EncodeToString(sum[:])
	p.mu.Lock()
	kept := p.creds[:0]
	for _, c := range p.creds {
		if c["token_hash"] != hash {
			kept = append(kept, c)
		}
	}
	p.creds = kept
	p.mu.Unlock()
	p.apply()
}

func (p *Plane) write() {
	p.mu.Lock()
	apps := []any{}
	for _, a := range p.apps {
		apps = append(apps, a)
	}
	raw, _ := json.Marshal(map[string]any{"generated_at": time.Now().UTC().Format(time.RFC3339Nano),
		"applications": apps, "credentials": p.creds})
	p.mu.Unlock()
	path := filepath.Join(p.dir, "policy.json")
	if err := os.WriteFile(path+".tmp", raw, 0o600); err != nil {
		p.t.Fatal(err)
	}
	if err := os.Rename(path+".tmp", path); err != nil {
		p.t.Fatal(err)
	}
}

// apply writes the policy and waits until the data plane has read it.
func (p *Plane) apply() {
	p.write()
	if p.cmd != nil {
		time.Sleep(450 * time.Millisecond)
	}
}

func freePort(t *testing.T) int {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port
}
