package cli

import (
	"bytes"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"meteorcloud/meteorcli/internal/registry"
	"meteorcloud/meteorcli/internal/stackfile"
)

const stackHost = "registry.example.com"

type fakeStacks struct {
	latest *registry.Stack
	pushed []registry.StackSave
	listed []registry.Stack
}

func (f *fakeStacks) List(context.Context) ([]registry.Stack, error) { return f.listed, nil }
func (f *fakeStacks) Get(_ context.Context, name string) (registry.Stack, error) {
	if f.latest == nil || !strings.EqualFold(f.latest.Name, name) {
		return registry.Stack{}, registry.ErrNoStack
	}
	return *f.latest, nil
}
func (f *fakeStacks) Push(_ context.Context, s registry.StackSave) (registry.StackSaved, error) {
	f.pushed = append(f.pushed, s)
	return registry.StackSaved{
		Artifact: registry.Stack{Name: s.Name, Version: "7"},
		Warnings: []registry.StackWarning{{Code: "image_not_pinned", Message: "db: not pinned"}},
	}, nil
}

const shopConfig = `{"name":"shop","services":{
 "web":{"build":{"context":"/src/web"},"image":"shop-web","environment":{"DB_PASSWORD":"${DB_PASSWORD}","DB_HOST":"db"},"ports":[{"published":"8080","target":80,"protocol":"tcp"}],"depends_on":{"db":{"condition":"service_healthy"}}},
 "db":{"image":"postgres:16","volumes":[{"type":"volume","source":"pg","target":"/var/lib/postgresql/data"}]}}}`

// stackEnv signs in to stackHost, fakes docker and the server, and runs in a
// directory with a compose.yaml.
func stackEnv(t *testing.T, config string) (*Env, *bytes.Buffer, *bytes.Buffer, *fakeStacks, *[][]string) {
	t.Helper()
	home := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, "config"))
	t.Setenv("HOME", home)
	store, err := registry.UserStore()
	if err != nil {
		t.Fatal(err)
	}
	if err := store.Put(registry.Account{Host: stackHost, Namespace: "acme", Access: "stack", Token: "rgt_x"}); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	t.Chdir(dir)
	if config != "" {
		_ = os.WriteFile("compose.yaml", []byte("services: {}\n"), 0o600)
	}
	var calls [][]string
	oldDocker, oldOutput, oldAPI, oldNow := docker, dockerOutput, stackAPI, now
	t.Cleanup(func() { docker, dockerOutput, stackAPI, now = oldDocker, oldOutput, oldAPI, oldNow })
	docker = func(_ context.Context, _ *Env, args ...string) error {
		if args[0] == "--config" {
			args = append([]string{"--config", "TMP"}, args[2:]...)
		}
		calls = append(calls, args)
		return nil
	}
	dockerOutput = func(_ context.Context, _ *Env, args ...string) ([]byte, error) {
		calls = append(calls, args)
		switch {
		case args[0] == "compose":
			return []byte(config), nil
		case args[0] == "image":
			return []byte(`["other/x@sha256:0000","` + stackHost + `/acme/shop-web@sha256:` + strings.Repeat("b", 64) + `"]` + "\n"), nil
		}
		return nil, errors.New("unexpected")
	}
	fake := &fakeStacks{}
	stackAPI = func(context.Context, registry.Account) (stackClient, error) { return fake, nil }
	now = func() time.Time { return time.Date(2026, 12, 1, 22, 15, 0, 0, time.UTC) }
	var stdout, stderr bytes.Buffer
	env := &Env{Stdout: &stdout, Stderr: &stderr, Getenv: func(string) string { return "" }}
	return env, &stdout, &stderr, fake, &calls
}

func joinCalls(calls [][]string) string {
	var lines []string
	for _, c := range calls {
		lines = append(lines, strings.Join(c, " "))
	}
	return strings.Join(lines, "\n")
}

func TestStackPushBuildsPushesAndSaves(t *testing.T) {
	env, stdout, stderr, fake, calls := stackEnv(t, shopConfig)
	if code := runStack(context.Background(), env, []string{"push", "--secret", "DB_PASSWORD"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	target := stackHost + "/acme/shop-web:20261201-2215"
	want := strings.Join([]string{
		"compose -f compose.yaml config --format json --no-interpolate",
		"compose -f compose.yaml build web",
		"tag shop-web " + target,
		"--config TMP push " + target,
		"image inspect --format {{json .RepoDigests}} " + target,
	}, "\n")
	if got := joinCalls(*calls); got != want {
		t.Fatalf("docker calls\n%s\nwant\n%s", got, want)
	}
	if len(fake.pushed) != 1 {
		t.Fatalf("pushed %d", len(fake.pushed))
	}
	s := fake.pushed[0]
	if s.Name != "shop" || s.ProjectName != "shop" || strings.Join(s.SecretEnv, ",") != "DB_PASSWORD" {
		t.Errorf("%+v", s)
	}
	db, web := s.Services[0], s.Services[1]
	if web["image"] != target || web["image_digest"] != "sha256:"+strings.Repeat("b", 64) {
		t.Errorf("web %v", web)
	}
	if db["image"] != "postgres:16" || db["image_digest"] != nil {
		t.Errorf("db %v", db)
	}
	if !strings.Contains(stdout.String(), "Saved stack shop version 7") || !strings.Contains(stderr.String(), "db: not pinned") {
		t.Errorf("stdout %q stderr %q", stdout, stderr)
	}
}

func TestStackPushKeepsTheStacksSettingsAndWarnsAboutUnsetReferences(t *testing.T) {
	env, _, stderr, fake, _ := stackEnv(t, shopConfig)
	fake.latest = &registry.Stack{Name: "shop", Version: "6", DeviceTypeIDs: []string{"dt-1"}, Spec: map[string]any{
		"project_name": "shop-old", "secret_env": []any{"API_TOKEN"}, "env": map[string]any{"MODE": "prod"},
	}}
	if code := runStack(context.Background(), env, []string{"push", "--no-build", "--set", "db=:17"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	s := fake.pushed[0]
	if s.ProjectName != "shop-old" || strings.Join(s.SecretEnv, ",") != "API_TOKEN" || s.DeviceTypeIDs[0] != "dt-1" || s.Env["MODE"] != "prod" {
		t.Errorf("%+v", s)
	}
	if s.Services[0]["image"] != "postgres:17" || s.Services[1]["image"] != "shop-web" {
		t.Errorf("%v", s.Services)
	}
	if !strings.Contains(stderr.String(), "${DB_PASSWORD} is neither a stack secret") {
		t.Errorf("stderr %q", stderr)
	}
}

func TestStackPushSetAloneBumpsTheSavedStack(t *testing.T) {
	env, _, stderr, fake, calls := stackEnv(t, "")
	fake.latest = &registry.Stack{Name: "shop", Spec: map[string]any{"project_name": "shop", "services": []any{
		map[string]any{"name": "web", "image": stackHost + "/acme/web:1.0", "image_digest": "sha256:" + strings.Repeat("a", 64)},
		map[string]any{"name": "db", "image": "postgres:16", "image_digest": "sha256:" + strings.Repeat("c", 64)},
	}}}
	args := []string{"push", "--name", "shop", "--set", "web=:1.1", "--version", "1.1"}
	if code := runStack(context.Background(), env, args); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if len(*calls) != 0 {
		t.Errorf("docker ran: %v", *calls)
	}
	s := fake.pushed[0]
	if s.Version != "1.1" || s.Services[0]["image"] != stackHost+"/acme/web:1.1" || s.Services[0]["image_digest"] != nil {
		t.Errorf("%+v", s)
	}
	// The untouched service keeps its pinned digest, so a moved postgres:16 tag does not change it.
	if s.Services[1]["image"] != "postgres:16" || s.Services[1]["image_digest"] != "sha256:"+strings.Repeat("c", 64) {
		t.Errorf("db %v", s.Services[1])
	}
	if code := runStack(context.Background(), env, []string{"push", "--name", "nope", "--set", "web=:2"}); code != 1 ||
		!strings.Contains(stderr.String(), "no stack named nope") {
		t.Errorf("exit %d: %s", code, stderr)
	}
	if code := runStack(context.Background(), env, []string{"push", "--name", "shop", "--set", "api=:2"}); code != 1 ||
		!strings.Contains(stderr.String(), "no service api") {
		t.Errorf("exit %d: %s", code, stderr)
	}
	if code := runStack(context.Background(), env, []string{"push"}); code != 1 || !strings.Contains(stderr.String(), "no Compose file") {
		t.Errorf("exit %d: %s", code, stderr)
	}
}

func TestStackPushDryRunTouchesNothing(t *testing.T) {
	env, stdout, stderr, fake, calls := stackEnv(t, shopConfig)
	stackAPI = func(context.Context, registry.Account) (stackClient, error) {
		t.Fatal("dry run reached the server")
		return nil, nil
	}
	if code := runStack(context.Background(), env, []string{"push", "--dry-run", "--tag", "v2", "--name", "web-shop"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if got := joinCalls(*calls); got != "compose -f compose.yaml config --format json --no-interpolate" {
		t.Errorf("docker calls %s", got)
	}
	out := stdout.String()
	for _, want := range []string{`"name": "web-shop"`, `"project_name": "shop"`, stackHost + `/acme/shop-web:v2`} {
		if !strings.Contains(out, want) {
			t.Errorf("no %s in %s", want, out)
		}
	}
	if len(fake.pushed) != 0 {
		t.Error("saved")
	}
}

func TestStackListAndGet(t *testing.T) {
	env, stdout, stderr, fake, _ := stackEnv(t, "")
	if code := runStack(context.Background(), env, []string{"ls"}); code != 0 || !strings.Contains(stdout.String(), "No stacks yet") {
		t.Fatalf("exit %d: %s %s", code, stdout, stderr)
	}
	stack := registry.Stack{Name: "shop", Version: "3", CreatedAt: "2026-12-01", Spec: map[string]any{"services": []any{
		map[string]any{"name": "web"}, map[string]any{"name": "db"},
	}}}
	fake.listed, fake.latest = []registry.Stack{stack}, &stack
	stdout.Reset()
	if code := runStack(context.Background(), env, []string{"ls"}); code != 0 || !strings.Contains(stdout.String(), "shop  3        web,db") {
		t.Errorf("exit %d: %q", code, stdout)
	}
	stdout.Reset()
	if code := runStack(context.Background(), env, []string{"get", "shop"}); code != 0 || !strings.Contains(stdout.String(), `"version": "3"`) {
		t.Errorf("exit %d: %s", code, stdout)
	}
	if code := runStack(context.Background(), env, []string{"get", "nope"}); code != 1 || !strings.Contains(stderr.String(), "no stack named nope") {
		t.Errorf("exit %d: %s", code, stderr)
	}
	if code := runStack(context.Background(), env, []string{"frobnicate"}); code != 2 {
		t.Errorf("exit %d", code)
	}
}

func TestPushTarget(t *testing.T) {
	a := registry.Account{Host: stackHost, Namespace: "acme"}
	cases := []struct {
		image    string
		explicit bool
		want     string
	}{
		{"shop-web", false, stackHost + "/acme/shop-web:T"},
		{"ghcr.io/me/web:1.2", true, stackHost + "/acme/web:1.2"},
		{"localhost:5000/web", true, stackHost + "/acme/web:T"},
		{stackHost + "/acme/team/web:3", true, stackHost + "/acme/team/web:3"},
	}
	for _, c := range cases {
		got, err := pushTarget(a, stackfileBuild(c.image, c.explicit), "T")
		if err != nil || got != c.want {
			t.Errorf("%s: %s, %v", c.image, got, err)
		}
	}
}

func stackfileBuild(image string, explicit bool) stackfile.Build {
	return stackfile.Build{Service: "web", Image: image, Explicit: explicit}
}

func TestStackPushChecksSetsBeforeBuilding(t *testing.T) {
	env, _, stderr, fake, calls := stackEnv(t, shopConfig)
	if code := runStack(context.Background(), env, []string{"push", "--set", "weeb=:2"}); code != 1 ||
		!strings.Contains(stderr.String(), "no service weeb") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if got := joinCalls(*calls); got != "compose -f compose.yaml config --format json --no-interpolate" {
		t.Errorf("docker ran more than the config read:\n%s", got)
	}
	if len(fake.pushed) != 0 {
		t.Error("saved")
	}
}

func TestStackPushRefusesSetOnAServiceItBuilds(t *testing.T) {
	env, _, stderr, fake, calls := stackEnv(t, shopConfig)
	if code := runStack(context.Background(), env, []string{"push", "--set", "web=:1.1"}); code != 1 ||
		!strings.Contains(stderr.String(), "web is built and pushed by this run") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if strings.Contains(joinCalls(*calls), "build") || len(fake.pushed) != 0 {
		t.Errorf("built or saved:\n%s", joinCalls(*calls))
	}
}

func TestStackPushRefusesTwoBuildsWithOnePushTarget(t *testing.T) {
	config := `{"name":"shop","services":{
 "a":{"build":{"context":"/src/a"},"image":"frontend/web:1"},
 "b":{"build":{"context":"/src/b"},"image":"backend/web:1"}}}`
	env, _, stderr, _, calls := stackEnv(t, config)
	if code := runStack(context.Background(), env, []string{"push"}); code != 1 ||
		!strings.Contains(stderr.String(), "would both push "+stackHost+"/acme/web:1") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if strings.Contains(joinCalls(*calls), "build") {
		t.Errorf("built anyway:\n%s", joinCalls(*calls))
	}
}

func TestStackPushUsesComposesResolvedImageName(t *testing.T) {
	raw := `{"name":"shop","services":{"web":{"build":{"context":"/src/web"},"image":"shop-web:${TAG:-1.0}"}}}`
	resolved := `{"name":"shop","services":{"web":{"build":{"context":"/src/web"},"image":"shop-web:2.0"}}}`
	env, _, stderr, fake, calls := stackEnv(t, raw)
	dockerOutput = func(_ context.Context, _ *Env, args ...string) ([]byte, error) {
		*calls = append(*calls, args)
		switch {
		case args[0] == "compose" && args[len(args)-1] == "--no-interpolate":
			return []byte(raw), nil
		case args[0] == "compose":
			return []byte(resolved), nil
		}
		return []byte("[]"), nil
	}
	if code := runStack(context.Background(), env, []string{"push"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	target := stackHost + "/acme/shop-web:2.0"
	if !strings.Contains(joinCalls(*calls), "tag shop-web:2.0 "+target) || fake.pushed[0].Services[0]["image"] != target {
		t.Errorf("calls:\n%s\nsaved %v", joinCalls(*calls), fake.pushed[0].Services)
	}
}
