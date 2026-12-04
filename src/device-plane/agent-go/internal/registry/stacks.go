package registry

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Stack is a saved stack version, as the server answers it.
type Stack struct {
	ID            string         `json:"id"`
	Name          string         `json:"name"`
	Version       string         `json:"version"`
	Spec          map[string]any `json:"spec"`
	DeviceTypeIDs []string       `json:"device_type_ids"`
	CreatedAt     string         `json:"created_at"`
}

// StackSave is what `meteorcli stack push` sends: the services of the stack
// builder (app/artifacts/kinds.py StackService on the server).
type StackSave struct {
	Name          string            `json:"name"`
	Version       string            `json:"version,omitempty"`
	ProjectName   string            `json:"project_name,omitempty"`
	Services      []map[string]any  `json:"services"`
	Env           map[string]string `json:"env,omitempty"`
	SecretEnv     []string          `json:"secret_env,omitempty"`
	HealthCheck   map[string]any    `json:"health_check,omitempty"`
	DeviceTypeIDs []string          `json:"device_type_ids,omitempty"`
	Description   *string           `json:"description,omitempty"`
	// Files ship next to compose.yaml; services mount them with "./path:/in/container".
	Files []StackFile `json:"files,omitempty"`
	// FilesFrom is the version whose files Keep entries copy.
	FilesFrom string `json:"files_from,omitempty"`
}

// StackFile is one file of a stack bundle: its content, or Keep to copy it
// from the version FilesFrom names.
type StackFile struct {
	Path string `json:"path"`
	// A pointer so an empty file still sends "" (unset means Keep).
	ContentBase64 *string `json:"content_base64,omitempty"`
	Keep          bool    `json:"keep,omitempty"`
}

// StackWarning is something worth a second look that did not stop the save.
type StackWarning struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

// StackSaved is the server's answer to a push.
type StackSaved struct {
	Artifact Stack          `json:"artifact"`
	Compose  string         `json:"compose"`
	Warnings []StackWarning `json:"warnings"`
}

// ErrNoStack is returned by Stacks.Get for a name that has no stack.
var ErrNoStack = errors.New("no such stack")

// Stacks saves and reads stack versions with a registry token whose access is
// "stack" (POST/GET /api/v1/registry/stacks on the control plane).
type Stacks struct {
	Account Account
	base    string // ".../api/v1/registry/stacks"
	client  *http.Client
}

// NewStacks finds the control plane through the registry's sign-in address.
func NewStacks(ctx context.Context, a Account) (Stacks, error) {
	client := newClient(2 * time.Minute)
	realm, err := discover(ctx, client, a.Host)
	if err != nil {
		return Stacks{}, err
	}
	realm.Path = strings.TrimSuffix(realm.Path, "token") + "stacks"
	return Stacks{Account: a, base: realm.String(), client: client}, nil
}

// List returns the newest version of every stack.
func (s Stacks) List(ctx context.Context) ([]Stack, error) {
	var out []Stack
	return out, s.do(ctx, http.MethodGet, s.base, nil, &out)
}

// Get returns the newest version of the stack, ErrNoStack when there is none.
func (s Stacks) Get(ctx context.Context, name string) (Stack, error) {
	var out Stack
	err := s.do(ctx, http.MethodGet, s.base+"/"+url.PathEscape(name), nil, &out)
	return out, err
}

// Push saves the next version (or the one given).
func (s Stacks) Push(ctx context.Context, save StackSave) (StackSaved, error) {
	var out StackSaved
	return out, s.do(ctx, http.MethodPost, s.base, save, &out)
}

func (s Stacks) do(ctx context.Context, method, target string, body, out any) error {
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return err
		}
		reader = bytes.NewReader(data)
	}
	req, err := http.NewRequestWithContext(ctx, method, target, reader)
	if err != nil {
		return err
	}
	req.SetBasicAuth("meteorcli", s.Account.Token)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	res, err := s.client.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	data, err := io.ReadAll(io.LimitReader(res.Body, 8<<20))
	if err != nil {
		return err
	}
	if res.StatusCode/100 == 2 {
		return json.Unmarshal(data, out)
	}
	var problem struct {
		Error struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"error"`
	}
	_ = json.Unmarshal(data, &problem)
	switch {
	case res.StatusCode == http.StatusUnauthorized:
		return errors.New("the registry token was refused; sign in again with 'meteorcli login'")
	case res.StatusCode == http.StatusNotFound && problem.Error.Code == "stack_not_found":
		return ErrNoStack
	case problem.Error.Message != "":
		return errors.New(problem.Error.Message)
	}
	return fmt.Errorf("the server answered HTTP %d", res.StatusCode)
}
