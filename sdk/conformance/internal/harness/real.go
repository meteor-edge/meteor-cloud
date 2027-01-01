package harness

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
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
	direct string          // the data plane itself, for probes that must not be recorded
	ctx    context.Context // the case deadline
	policy string
	logf   string
	exited chan struct{}

	mu       sync.Mutex
	apps     map[string]map[string]any // slug -> application
	creds    []map[string]any
	nextCred int // credential ids only go up, so a rotation never reuses one
	defs     map[string]ClientDef
}

func newRealServer(ctx context.Context, binary, dir string, c *Case, tok *tokens) (*realServer, error) {
	s := &realServer{tok: tok, policy: filepath.Join(dir, "policy.json"), logf: filepath.Join(dir, "dataplane.log"),
		apps: map[string]map[string]any{}, defs: c.Clients, ctx: ctx}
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
	target, err := s.launch(ctx, binary)
	if err != nil {
		return nil, err
	}
	for name := range c.Clients { // first policy load
		if err := s.waitToken(tok.currentToken(name), true); err != nil {
			s.Close()
			return nil, err
		}
	}
	rp := httputil.NewSingleHostReverseProxy(target)
	rp.FlushInterval = -1 // stream WebSocket and long answers through at once
	s.proxy = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.rec.recordHTTP(r)
		rp.ServeHTTP(w, r)
	}))
	return s, nil
}

// launch starts the data plane and waits until it is healthy. Another process can
// take a free port before the data plane binds it, so that case gets new ports.
func (s *realServer) launch(ctx context.Context, binary string) (*url.URL, error) {
	for attempt := 1; ; attempt++ {
		target, err := s.start(ctx, binary)
		if err == nil {
			return target, nil
		}
		log := tail(s.logf, 2000)
		s.Close()
		if attempt == 3 || !strings.Contains(log, "address already in use") {
			return nil, fmt.Errorf("%w; log: %s", err, log)
		}
	}
}

func (s *realServer) start(ctx context.Context, binary string) (*url.URL, error) {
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
	proc := exec.Command(binary)
	proc.Env = []string{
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
	proc.Stdout, proc.Stderr = logFile, logFile
	if err := proc.Start(); err != nil {
		logFile.Close()
		return nil, fmt.Errorf("start data plane: %w", err)
	}
	exited := make(chan struct{})
	s.proc, s.exited = proc, exited
	go func() { _ = proc.Wait(); logFile.Close(); close(exited) }()
	target, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", port))
	s.direct = target.String()
	return target, waitHealthy(ctx, s.direct+"/healthz", 15*time.Second, exited)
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

// waitToken waits until the data plane accepts (or refuses) a token, which shows
// it has read the policy file. It asks the data plane directly, so the probe is
// not among the recorded requests.
func (s *realServer) waitToken(token string, accepted bool) error {
	want := http.StatusOK
	if !accepted {
		want = http.StatusUnauthorized
	}
	ctx, cancel := context.WithTimeout(s.ctx, 10*time.Second)
	defer cancel()
	last := 0
	for ctx.Err() == nil {
		attempt, stop := context.WithTimeout(ctx, 2*time.Second)
		req, _ := http.NewRequestWithContext(attempt, http.MethodGet, s.direct+"/v1/whoami", nil)
		req.Header.Set("Authorization", "Bearer "+token)
		if resp, err := http.DefaultClient.Do(req); err == nil {
			resp.Body.Close()
			last = resp.StatusCode
		}
		stop()
		if last == want {
			return nil
		}
		select {
		case <-ctx.Done():
		case <-time.After(policyPoll / 3):
		}
	}
	return fmt.Errorf("data plane did not apply the policy: whoami answered %d, want %d", last, want)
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
		if err := s.writePolicy(); err != nil {
			return err
		}
		if err := s.waitToken(next, true); err != nil {
			return err
		}
		old, _, err := s.tok.rotate(client)
		if err != nil {
			return err
		}
		s.removeCredential(old)
		if err := s.writePolicy(); err != nil {
			return err
		}
		return s.waitToken(old, false)
	case "revoke_token":
		old := s.tok.currentToken(client)
		s.removeCredential(old)
		if err := s.writePolicy(); err != nil {
			return err
		}
		return s.waitToken(old, false)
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

func waitHealthy(ctx context.Context, u string, limit time.Duration, exited <-chan struct{}) error {
	ctx, cancel := context.WithTimeout(ctx, limit)
	defer cancel()
	for ctx.Err() == nil {
		select {
		case <-exited:
			return errors.New("data plane stopped while starting")
		default:
		}
		attempt, stop := context.WithTimeout(ctx, 2*time.Second)
		req, _ := http.NewRequestWithContext(attempt, http.MethodGet, u, nil)
		resp, err := http.DefaultClient.Do(req)
		stop()
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return nil
			}
		}
		select {
		case <-ctx.Done():
		case <-time.After(50 * time.Millisecond):
		}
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
