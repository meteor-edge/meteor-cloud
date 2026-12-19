package harness

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"
)

const (
	orgID      = "11111111-1111-1111-1111-111111111111"
	otherOrgID = "22222222-2222-2222-2222-222222222222"
	// policyPoll is how often the data plane reads the policy file in tests.
	policyPoll = 150 * time.Millisecond
)

// realServer is the data plane binary (in-memory storage and bus) behind a
// recording reverse proxy, with a policy file the harness controls.
type realServer struct {
	rec    recorder
	tok    *tokens
	proc   *exec.Cmd
	proxy  *httptest.Server
	policy string
	logf   string
	exited chan struct{}

	mu       sync.Mutex
	apps     map[string]map[string]any // slug -> application
	creds    []map[string]any
	nextCred int // credential ids only go up, so a rotation never reuses one
	defs     map[string]ClientDef
}

func newRealServer(binary, dir string, c *Case, tok *tokens) (*realServer, error) {
	s := &realServer{tok: tok, policy: filepath.Join(dir, "policy.json"), logf: filepath.Join(dir, "dataplane.log"),
		apps: map[string]map[string]any{}, defs: c.Clients}
	for i, a := range c.Apps {
		org := orgID
		if a.Org == "other" {
			org = otherOrgID
		}
		s.apps[a.Slug] = map[string]any{
			"id":              fmt.Sprintf("aaaaaaaa-0000-0000-0000-%012d", i+1),
			"organization_id": org,
			"slug":            a.Slug,
			"permissions": map[string]any{
				"publish": orEmpty(a.Publish), "subscribe": orEmpty(a.Subscribe), "read": orEmpty(a.Read),
				"receive_commands": a.ReceiveCommands, "send_commands": orEmpty(a.SendCommands),
			},
		}
	}
	for name := range c.Clients {
		s.addCredential(name, tok.currentToken(name))
	}
	if err := s.writePolicy(); err != nil {
		return nil, err
	}
	port, err := freePort()
	if err != nil {
		return nil, err
	}
	opsPort, err := freePort()
	if err != nil {
		return nil, err
	}
	logFile, err := os.Create(s.logf)
	if err != nil {
		return nil, err
	}
	s.proc = exec.Command(binary)
	s.proc.Env = []string{
		"PATH=" + os.Getenv("PATH"),
		fmt.Sprintf("DATAPLANE_HTTP_ADDR=127.0.0.1:%d", port),
		fmt.Sprintf("DATAPLANE_OPS_ADDR=127.0.0.1:%d", opsPort),
		"DATAPLANE_STORAGE=memory",
		"DATAPLANE_BUS=memory",
		"DATAPLANE_POLICY_FILE=" + s.policy,
		"DATAPLANE_POLICY_INTERVAL=" + policyPoll.String(),
		"DATAPLANE_COMMAND_ACK_TIMEOUT=400ms",
		"DATAPLANE_LIFECYCLE_EVENTS=false",
		"LOG_LEVEL=warn",
	}
	s.proc.Stdout, s.proc.Stderr = logFile, logFile
	if err := s.proc.Start(); err != nil {
		logFile.Close()
		return nil, fmt.Errorf("start data plane: %w", err)
	}
	s.exited = make(chan struct{})
	go func() { _ = s.proc.Wait(); logFile.Close(); close(s.exited) }()
	target, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", port))
	if err := waitHealthy(target.String()+"/healthz", 15*time.Second); err != nil {
		s.Close()
		return nil, fmt.Errorf("%w; log: %s", err, tail(s.logf, 2000))
	}
	time.Sleep(2 * policyPoll) // first policy load
	rp := httputil.NewSingleHostReverseProxy(target)
	rp.FlushInterval = -1 // stream WebSocket and long answers through at once
	s.proxy = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.rec.recordHTTP(r)
		rp.ServeHTTP(w, r)
	}))
	return s, nil
}

func orEmpty(v []string) []string {
	if v == nil {
		return []string{}
	}
	return v
}

func (s *realServer) addCredential(client, token string) {
	def := s.defs[client]
	app := s.apps[def.App]
	env := def.Environment
	if env == "" {
		env = "test"
	}
	var device any
	if def.DeviceID != "" {
		device = def.DeviceID
	}
	sum := sha256.Sum256([]byte(token))
	s.nextCred++
	s.creds = append(s.creds, map[string]any{
		"id":              fmt.Sprintf("cccccccc-0000-0000-0000-%012d", s.nextCred),
		"organization_id": app["organization_id"],
		"application_id":  app["id"],
		"device_id":       device,
		"environment":     env,
		"token_hash":      hex.EncodeToString(sum[:]),
		"expires_at":      time.Now().Add(time.Hour).UTC().Format(time.RFC3339),
	})
}

func (s *realServer) removeCredential(token string) {
	sum := sha256.Sum256([]byte(token))
	hash := hex.EncodeToString(sum[:])
	kept := s.creds[:0]
	for _, c := range s.creds {
		if c["token_hash"] != hash {
			kept = append(kept, c)
		}
	}
	s.creds = kept
}

func (s *realServer) writePolicy() error {
	apps := make([]any, 0, len(s.apps))
	for _, a := range s.apps {
		apps = append(apps, a)
	}
	raw, err := json.Marshal(map[string]any{
		"generated_at": time.Now().UTC().Format(time.RFC3339Nano),
		"applications": apps,
		"credentials":  s.creds,
	})
	if err != nil {
		return err
	}
	return writeAtomic(s.policy, string(raw))
}

// apply writes the policy and waits until the data plane has read it.
func (s *realServer) apply() error {
	if err := s.writePolicy(); err != nil {
		return err
	}
	time.Sleep(3 * policyPoll)
	return nil
}

func (s *realServer) URL() string { return s.proxy.URL }

func (s *realServer) Requests() ([]Recorded, []string) { return s.rec.snapshot() }

func (s *realServer) Action(name, client, content string) error {
	if handled, err := tokenActions(s.tok, name, client, content); handled {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	switch name {
	case "rotate_token":
		// Like the control plane: the new credential works before the file changes,
		// and the old one is revoked after.
		next, ok := s.peekNext(client)
		if !ok {
			return fmt.Errorf("client %q has no more tokens", client)
		}
		s.addCredential(client, next)
		if err := s.apply(); err != nil {
			return err
		}
		old, _, err := s.tok.rotate(client)
		if err != nil {
			return err
		}
		s.removeCredential(old)
		return s.apply()
	case "revoke_token":
		s.removeCredential(s.tok.currentToken(client))
		return s.apply()
	}
	return errUnknownAction(name)
}

func (s *realServer) peekNext(client string) (string, bool) {
	s.tok.mu.Lock()
	i := s.tok.current[client]
	s.tok.mu.Unlock()
	return s.tok.token(client, i+2)
}

func (s *realServer) Close() {
	if s.proxy != nil {
		s.proxy.CloseClientConnections()
		s.proxy.Close()
	}
	if s.proc != nil && s.proc.Process != nil {
		_ = s.proc.Process.Signal(os.Interrupt)
		select {
		case <-s.exited:
		case <-time.After(5 * time.Second):
			_ = s.proc.Process.Kill()
			<-s.exited
		}
	}
}

// Log returns the end of the data plane's log, for failure reports.
func (s *realServer) Log() string { return tail(s.logf, 3000) }

func freePort() (int, error) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port, nil
}

func waitHealthy(u string, limit time.Duration) error {
	deadline := time.Now().Add(limit)
	for time.Now().Before(deadline) {
		resp, err := http.Get(u)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return nil
			}
		}
		time.Sleep(50 * time.Millisecond)
	}
	return fmt.Errorf("data plane not healthy within %s", limit)
}

func tail(path string, n int) string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	if len(raw) > n {
		raw = raw[len(raw)-n:]
	}
	return string(raw)
}
