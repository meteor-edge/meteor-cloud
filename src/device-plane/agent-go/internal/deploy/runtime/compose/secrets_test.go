package compose

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/deploy/runtime"
	"meteorcloud/meteorcli/internal/helper"
)

func secretSetup(t *testing.T) (Runtime, *scripted, string, string) {
	t.Helper()
	root := t.TempDir()
	h := &scripted{out: map[string]helper.DockerOutput{
		"compose.up": {OK: true}, "compose.ps": {OK: true, Output: `{"Service":"db","State":"running"}`},
	}}
	art := filepath.Join(t.TempDir(), "a")
	_ = os.WriteFile(art, []byte("services: {}\n"), 0o600)
	return Runtime{Helper: h, Dir: root}, h, art, filepath.Join(root, "shop", envFile)
}

func TestStackSecretsJoinTheEnvFile(t *testing.T) {
	r, h, art, file := secretSetup(t)
	w := runtime.Workload{
		Key:      "shop",
		Artifact: art,
		Spec:     runtime.Spec{"env": map[string]any{"LOG": "info"}, "secret_env": []any{"DB_PASSWORD"}},
		SecretEnv: func(context.Context) (map[string]string, error) {
			return map[string]string{"DB_PASSWORD": "s3 cret"}, nil
		},
	}
	if _, err := r.Apply(context.Background(), w); err != nil {
		t.Fatal(err)
	}
	body, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(body), "LOG=") || !strings.Contains(string(body), "DB_PASSWORD='s3 cret'") {
		t.Fatalf("env file = %q", body)
	}
	if st, _ := os.Stat(file); st.Mode().Perm() != 0o600 {
		t.Errorf("env file mode %v", st.Mode())
	}
	var req helper.ComposeRequest
	_ = json.Unmarshal(h.params["compose.up"], &req)
	if req.EnvFile != file {
		t.Fatalf("compose.up %+v", req)
	}
	// The spec's own env map is left as it was.
	if _, ok := w.Spec.Env("env")["DB_PASSWORD"]; ok {
		t.Error("secret leaked into the spec")
	}
}

func TestStackSecretsAlone(t *testing.T) {
	r, _, art, file := secretSetup(t)
	w := runtime.Workload{
		Key: "shop", Artifact: art, Spec: runtime.Spec{"secret_env": []any{"TOKEN"}},
		SecretEnv: func(context.Context) (map[string]string, error) { return map[string]string{"TOKEN": "x"}, nil },
	}
	if _, err := r.Apply(context.Background(), w); err != nil {
		t.Fatal(err)
	}
	if body, _ := os.ReadFile(file); string(body) == "" {
		t.Fatal("no env file")
	}
	// A next version without env or secrets must not keep the old values.
	w.Spec, w.SecretEnv = runtime.Spec{}, nil
	if _, err := r.Apply(context.Background(), w); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(file); !os.IsNotExist(err) {
		t.Error("stale env file kept")
	}
}

func TestStackSecretsThatDoNotMatchFail(t *testing.T) {
	r, h, art, file := secretSetup(t)
	cases := map[string]func(context.Context) (map[string]string, error){
		"missing": nil,
		"other": func(context.Context) (map[string]string, error) {
			return map[string]string{"OTHER": "x"}, nil
		},
		"extra": func(context.Context) (map[string]string, error) {
			return map[string]string{"TOKEN": "x", "OTHER": "y"}, nil
		},
		"error": func(context.Context) (map[string]string, error) { return nil, errors.New("offline") },
	}
	for name, fn := range cases {
		w := runtime.Workload{Key: "shop", Artifact: art, Spec: runtime.Spec{"secret_env": []any{"TOKEN"}}, SecretEnv: fn}
		if _, err := r.Apply(context.Background(), w); err == nil {
			t.Errorf("%s: applied", name)
		}
	}
	if _, ok := h.params["compose.up"]; ok {
		t.Error("compose up ran without the secrets")
	}
	if _, err := os.Stat(file); !os.IsNotExist(err) {
		t.Error("env file written")
	}
}

func TestFailedSecretsLeaveTheRunningProjectsFiles(t *testing.T) {
	r, _, art, _ := secretSetup(t)
	ok := runtime.Workload{Key: "shop", Artifact: art, Spec: runtime.Spec{}}
	if _, err := r.Apply(context.Background(), ok); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(r.Dir, "shop")
	before := snapshot(t, dir)
	next := filepath.Join(t.TempDir(), "b")
	_ = os.WriteFile(next, []byte("services: {web: {image: web:2}}\n"), 0o600)
	failing := runtime.Workload{
		Key: "shop", Artifact: next, Spec: runtime.Spec{"secret_env": []any{"TOKEN"}},
		SecretEnv: func(context.Context) (map[string]string, error) { return nil, errors.New("offline") },
	}
	if _, err := r.Apply(context.Background(), failing); err == nil {
		t.Fatal("applied without its secrets")
	}
	if after := snapshot(t, dir); after != before {
		t.Errorf("project files changed:\n%s\nwas\n%s", after, before)
	}
}

// snapshot is every file of dir with its contents.
func snapshot(t *testing.T, dir string) string {
	t.Helper()
	var b strings.Builder
	_ = filepath.WalkDir(dir, func(path string, d os.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			body, _ := os.ReadFile(path)
			b.WriteString(path + "=" + string(body) + "\n")
		}
		return nil
	})
	return b.String()
}
