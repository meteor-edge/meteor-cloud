package cli

import (
	"bytes"
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	goruntime "runtime"
	"slices"
	"strings"
	"testing"
	"time"

	"meteorcloud/meteorcli/internal/registry"
	"meteorcloud/meteorcli/internal/stackfile"
)

const stackHost = "registry.example.com"

// realDockerOutput is the docker CLI itself, for tests that need real Compose.
var realDockerOutput = dockerOutput

// configEnv is the environment the faked `docker compose config` ran with.
var configEnv []string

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
	configEnv, bakeInputs = nil, nil
	oldDocker, oldOutput, oldAPI, oldNow, oldLookup := docker, dockerOutput, stackAPI, now, lookupEnv
	t.Cleanup(func() {
		docker, dockerOutput, stackAPI, now, lookupEnv = oldDocker, oldOutput, oldAPI, oldNow, oldLookup
	})
	lookupEnv = func(string) (string, bool) { return "", false }
	docker = func(_ context.Context, _ *Env, args ...string) error {
		if args[0] == "--config" {
			args = append([]string{"--config", "TMP"}, args[2:]...)
		}
		args = recordBakeFile(args)
		// A pushing bake reports each target's digest in its metadata file.
		for i, a := range args {
			if a == "--metadata-file" {
				_ = os.WriteFile(args[i+1], []byte(`{"web":{"containerimage.digest":"sha256:`+strings.Repeat("b", 64)+`"}}`), 0o600)
				args = append(append([]string{}, args[:i+1]...), append([]string{"META"}, args[i+2:]...)...)
				break
			}
		}
		calls = append(calls, args)
		return nil
	}
	dockerOutput = func(_ context.Context, _ *Env, environ []string, args ...string) ([]byte, error) {
		calls = append(calls, args)
		if args[0] == "compose" {
			configEnv = environ
		}
		switch {
		case args[0] == "compose":
			return []byte(config), nil
		case args[0] == "buildx" && args[1] == "inspect":
			return []byte("Name: meteorcli\n"), nil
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

// bakeInputs are the files bake was given, read before they are removed.
var bakeInputs []string

// recordBakeFile keeps the bake file's content and names it BAKE in args.
func recordBakeFile(args []string) []string {
	for i, a := range args {
		if a == "-f" && i > 0 && args[i-1] == "bake" {
			data, _ := os.ReadFile(args[i+1])
			bakeInputs = append(bakeInputs, string(data))
			return append(append(append([]string{}, args[:i+1]...), "BAKE"), args[i+2:]...)
		}
	}
	return args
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
		"compose --env-file /dev/null -f compose.yaml config --format json --no-interpolate --no-env-resolution",
		"buildx inspect meteorcli",
		"--config TMP buildx bake -f BAKE --builder meteorcli --metadata-file META --set web.tags=" + target + " --set web.platform=linux/arm64,linux/amd64 --set web.output=type=registry web",
	}, "\n")
	if got := joinCalls(*calls); got != want {
		t.Fatalf("docker calls\n%s\nwant\n%s", got, want)
	}
	// Bake gets only what builds web: no environment, which may name
	// deploy-time ${DB_PASSWORD:?} values, and no db.
	if len(bakeInputs) != 1 || bakeInputs[0] != `{"services":{"web":{"build":{"context":"/src/web"},"image":"shop-web"}}}` {
		t.Errorf("bake input %q", bakeInputs)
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
	// db was not changed: it keeps its digest even if postgres:16 has moved since.
	if s.Services[1]["image_digest"] != "sha256:"+strings.Repeat("c", 64) {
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

func TestStackPushSetAloneKeepsTheStacksFiles(t *testing.T) {
	env, _, stderr, fake, _ := stackEnv(t, "")
	fake.latest = &registry.Stack{ID: "v1-id", Name: "web", Spec: map[string]any{"project_name": "web",
		"services": []any{map[string]any{"name": "web", "image": stackHost + "/acme/web:1.0", "files": []any{"./nginx.conf:/etc/nginx/nginx.conf:ro"}}},
		"files":    []any{map[string]any{"path": "nginx.conf", "size_bytes": float64(3), "sha256": strings.Repeat("a", 64)}},
	}}
	if code := runStack(context.Background(), env, []string{"push", "--name", "web", "--set", "web=:1.1"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	s := fake.pushed[0]
	if s.FilesFrom != "v1-id" || len(s.Files) != 1 || !s.Files[0].Keep || s.Files[0].Path != "nginx.conf" {
		t.Fatalf("files %+v from %q", s.Files, s.FilesFrom)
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
	if got := joinCalls(*calls); got != "compose --env-file /dev/null -f compose.yaml config --format json --no-interpolate --no-env-resolution" {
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
		// In the namespace without a tag: the whole path, with --tag.
		{stackHost + "/acme/team/web", true, stackHost + "/acme/team/web:T"},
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

func TestStackPushRefusesBadSetsBeforePushing(t *testing.T) {
	env, _, stderr, fake, calls := stackEnv(t, shopConfig)
	for _, c := range []struct{ set, want string }{
		{"weeb=:2", "no service weeb"},
		{"db", "use SERVICE=IMAGE"},
		{"web=:1.1", "web is built and pushed by this command"},
	} {
		*calls = nil
		stderr.Reset()
		if code := runStack(context.Background(), env, []string{"push", "--set", c.set}); code != 1 || !strings.Contains(stderr.String(), c.want) {
			t.Errorf("--set %s: exit %d: %s", c.set, code, stderr)
		}
		for _, call := range *calls {
			if call[0] != "compose" || call[len(call)-1] != "--no-env-resolution" {
				t.Errorf("--set %s: docker %v ran", c.set, call)
			}
		}
	}
	if len(fake.pushed) != 0 {
		t.Error("saved")
	}
	// With --no-build, web is not pushed here: pointing it at another image is fine.
	if code := runStack(context.Background(), env, []string{"push", "--no-build", "--set", "web=:1.1"}); code != 0 {
		t.Errorf("exit %d: %s", code, stderr)
	}
}

func TestStackPushRefusesTwoBuildsWithOneTarget(t *testing.T) {
	config := `{"name":"shop","services":{
 "a":{"build":{"context":"/src/a"},"image":"frontend/web:1"},
 "b":{"build":{"context":"/src/b"},"image":"backend/web:1"}}}`
	env, _, stderr, _, calls := stackEnv(t, config)
	if code := runStack(context.Background(), env, []string{"push"}); code != 1 || !strings.Contains(stderr.String(), "would both be pushed as "+stackHost+"/acme/web:1") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if len(*calls) != 1 {
		t.Errorf("docker ran after the config: %s", joinCalls(*calls))
	}
}

func TestStackPushReadsComposeWithoutTheDevelopersVariables(t *testing.T) {
	t.Setenv("DB_PASSWORD", "sentinel-not-a-secret")
	t.Setenv("DOCKER_HOST", "unix:///run/docker.sock")
	env, _, stderr, _, _ := stackEnv(t, shopConfig)
	_ = os.WriteFile(".env", []byte("# local\nexport TAG='2.0'\nCOMPOSE_PROJECT_NAME=\"shop\" # name\nDB_PASSWORD=dotenv\n"), 0o600)
	if code := runStack(context.Background(), env, []string{"push", "--dry-run"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	joined := strings.Join(configEnv, "\n")
	if strings.Contains(joined, "DB_PASSWORD") || strings.Contains(joined, "sentinel") || strings.Contains(joined, "TAG=") {
		t.Errorf("compose config ran with %s", joined)
	}
	if strings.Contains(joined, "DOCKER_HOST") {
		t.Errorf("compose config got DOCKER_HOST: %s", joined)
	}
	for _, want := range []string{"COMPOSE_PROJECT_NAME=shop"} {
		if !strings.Contains(joined, want) {
			t.Errorf("no %s in %s", want, joined)
		}
	}
}

func TestReadDotenvTakesBothSeparators(t *testing.T) {
	path := filepath.Join(t.TempDir(), ".env")
	_ = os.WriteFile(path, []byte("TAG: 2.0\nURL=http://x:80\nexport MODE: 'prod'\n"), 0o600)
	got, err := readDotenv(path)
	if err != nil || got["TAG"] != "2.0" || got["URL"] != "http://x:80" || got["MODE"] != "prod" {
		t.Errorf("%v, %v", got, err)
	}
}

func TestImageNamesComeFromTheShellThenDotenv(t *testing.T) {
	config := `{"name":"shop","services":{"web":{"image":"web:${TAG:-1.0}"},"edge":{"image":"edge:release${TAG-1.0}"},"db":{"image":"db:${DB_TAG}"}}}`
	env, stdout, stderr, _, _ := stackEnv(t, config)
	// The shell wins over .env, also when it sets a variable empty: then
	// ${TAG:-1.0} is 1.0 but ${TAG-1.0} is empty, as Compose builds them.
	shell := map[string]string{"DB_TAG": "16", "TAG": ""}
	lookupEnv = func(name string) (string, bool) { v, ok := shell[name]; return v, ok }
	_ = os.WriteFile(".env", []byte("TAG=2.0\nDB_TAG=15\n"), 0o600)
	if code := runStack(context.Background(), env, []string{"push", "--dry-run"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	for _, want := range []string{`"image": "web:1.0"`, `"image": "edge:release"`, `"image": "db:16"`} {
		if !strings.Contains(stdout.String(), want) {
			t.Errorf("no %s in %s", want, stdout)
		}
	}
	delete(shell, "TAG")
	stdout.Reset()
	if code := runStack(context.Background(), env, []string{"push", "--dry-run"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	for _, want := range []string{`"image": "web:2.0"`, `"image": "edge:release2.0"`} {
		if !strings.Contains(stdout.String(), want) {
			t.Errorf("no %s in %s", want, stdout)
		}
	}
}

func TestPushTargetsCollide(t *testing.T) {
	config := `{"name":"shop","services":{
 "a":{"build":{"context":"/src/a"},"image":"` + stackHost + `/acme/web:latest"},
 "b":{"build":{"context":"/src/b"},"image":"web:latest"}}}`
	env, _, stderr, _, _ := stackEnv(t, config)
	if code := runStack(context.Background(), env, []string{"push"}); code != 1 || !strings.Contains(stderr.String(), "would both be pushed as "+stackHost+"/acme/web:latest") {
		t.Fatalf("exit %d: %s", code, stderr)
	}
}

func TestKeepReferencesTurnsGivenValuesBack(t *testing.T) {
	services := []map[string]any{
		{"name": "bare", "environment": map[string]string{"HOME": "/home/dev", "MODE": "prod", "PATH": "/bin"}},
		{"name": "literal", "environment": map[string]string{"HOME": "/home/dev"}},
	}
	var probedWith []string
	// As a Compose that fills in bare entries: "bare" follows the given HOME, "literal" does not.
	probe := func(environ []string) (map[string]map[string]string, error) {
		probedWith = environ
		home := ""
		for _, kv := range environ {
			if v, ok := strings.CutPrefix(kv, "HOME="); ok {
				home = v
			}
		}
		return map[string]map[string]string{"bare": {"HOME": home}, "literal": {"HOME": "/home/dev"}}, nil
	}
	names := keepReferences(services, []string{"HOME=/home/dev", "PATH=/usr/bin"}, probe)
	bare, literal := services[0]["environment"].(map[string]string), services[1]["environment"].(map[string]string)
	if bare["HOME"] != "${HOME}" || bare["MODE"] != "prod" || bare["PATH"] != "/bin" || strings.Join(names, ",") != "HOME" {
		t.Errorf("%v %v", bare, names)
	}
	if literal["HOME"] != "/home/dev" {
		t.Errorf("an explicit HOME: /home/dev became %q", literal["HOME"])
	}
	if !slices.Equal(probedWith, []string{"HOME=/home/dev/", "PATH=/usr/bin:/nonexistent/meteorcli-probe"}) {
		t.Errorf("probed with %v", probedWith)
	}

	// No probe answer: never ship a value that may be the developer's.
	services = []map[string]any{{"name": "literal", "environment": map[string]string{"HOME": "/home/dev"}}}
	keepReferences(services, []string{"HOME=/home/dev"}, func([]string) (map[string]map[string]string, error) {
		return nil, errors.New("compose failed")
	})
	if got := services[0]["environment"].(map[string]string)["HOME"]; got != "${HOME}" {
		t.Errorf("without a probe: %q", got)
	}
	// Nothing to tell apart: no second compose run.
	keepReferences([]map[string]any{{"name": "a", "environment": map[string]string{"MODE": "x"}}}, []string{"HOME=/h"},
		func([]string) (map[string]map[string]string, error) { t.Fatal("probed"); return nil, nil })
}

func TestServiceEnvironments(t *testing.T) {
	got, err := serviceEnvironments([]byte(`{"services":{"a":{"environment":{"A":"1","B":null}},"b":{"environment":["C=2","D"]},"c":{}}}`))
	want := map[string]map[string]string{"a": {"A": "1"}, "b": {"C": "2"}, "c": {}}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Errorf("%v %v", got, err)
	}
}

// With real Compose: a bare entry naming a variable Compose is given (HOME,
// PATH) never ships the developer's value, on any Compose version.
func TestRealComposeKeepsBareEntriesAsReferences(t *testing.T) {
	if _, err := exec.LookPath("docker"); err != nil {
		t.Skip("no docker")
	}
	// stackEnv moves HOME; Compose is found in the same Docker settings as by this check.
	if os.Getenv("DOCKER_CONFIG") == "" {
		if home, err := os.UserHomeDir(); err == nil {
			t.Setenv("DOCKER_CONFIG", filepath.Join(home, ".docker"))
		}
	}
	if exec.Command("docker", "compose", "version").Run() != nil {
		t.Skip("no docker compose")
	}
	env, stdout, stderr, _, _ := stackEnv(t, "")
	dockerOutput = realDockerOutput
	t.Setenv("DOCKER_PASSWORD", "sentinel-docker-password")
	// "api" writes the developer's HOME out: that literal stays. "web"'s env_file
	// is left out, never read into its environment.
	compose := "name: shop\nservices:\n  web:\n    image: nginx:1.27\n    env_file: app.env\n    environment:\n      - HOME\n      - DOCKER_PASSWORD\n      - PATH\n      - LITERAL=x\n" +
		"  api:\n    image: nginx:1.27\n    environment:\n      HOME: " + os.Getenv("HOME") + "\n"
	if err := os.WriteFile("compose.yaml", []byte(compose), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("app.env", []byte("APP_PASSWORD=sentinel-env-file\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if code := runStack(context.Background(), env, []string{"push", "--dry-run"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	out := stdout.String()
	for _, leak := range []string{"sentinel", os.Getenv("PATH")} {
		if strings.Contains(out, leak) {
			t.Errorf("%q in the stack:\n%s", leak, out)
		}
	}
	if n := strings.Count(out, `"HOME": "`+os.Getenv("HOME")+`"`); n != 1 {
		t.Errorf("the written-out HOME is there %d times, want once (api):\n%s", n, out)
	}
	for _, want := range []string{`"HOME": "${HOME}"`, `"DOCKER_PASSWORD": "${DOCKER_PASSWORD}"`, `"PATH": "${PATH}"`, `"LITERAL": "x"`} {
		if !strings.Contains(out, want) {
			t.Errorf("no %s in\n%s", want, out)
		}
	}
}

func TestStackPushBuildsForTheGivenPlatformsWithTheGivenBuilder(t *testing.T) {
	env, stdout, stderr, _, calls := stackEnv(t, shopConfig)
	if code := runStack(context.Background(), env, []string{"push", "--platform", "linux/arm/v7, linux/arm64", "--builder", "ci"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	got := joinCalls(*calls)
	if strings.Contains(got, "buildx inspect") || !strings.Contains(got, "--builder ci") || !strings.Contains(got, "--set web.platform=linux/arm/v7,linux/arm64") {
		t.Errorf("docker calls\n%s", got)
	}
	if !strings.Contains(stdout.String(), "Building web for linux/arm/v7, linux/arm64") {
		t.Errorf("stdout %s", stdout)
	}
	if code := runStack(context.Background(), env, []string{"push", "--platform", "arm64"}); code != 2 || !strings.Contains(stderr.String(), "use os/arch") {
		t.Errorf("exit %d: %s", code, stderr)
	}
}

func TestStackPushMakesItsBuilderOnce(t *testing.T) {
	env, _, stderr, _, calls := stackEnv(t, shopConfig)
	inner := dockerOutput
	dockerOutput = func(ctx context.Context, e *Env, environ []string, args ...string) ([]byte, error) {
		if args[0] == "buildx" {
			*calls = append(*calls, args)
			return nil, errors.New("no builder")
		}
		return inner(ctx, e, environ, args...)
	}
	if code := runStack(context.Background(), env, []string{"push"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if got := joinCalls(*calls); !strings.Contains(got, "buildx create --name meteorcli --driver docker-container") {
		t.Errorf("docker calls\n%s", got)
	}
}

func TestStackBuild(t *testing.T) {
	env, stdout, stderr, fake, calls := stackEnv(t, shopConfig)
	stackAPI = func(context.Context, registry.Account) (stackClient, error) {
		t.Fatal("stack build reached the server")
		return nil, nil
	}
	if code := runStack(context.Background(), env, []string{"build"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	want := "buildx bake -f BAKE --builder meteorcli --set web.platform=linux/arm64,linux/amd64 --set web.output=type=cacheonly web"
	if got := joinCalls(*calls); !strings.HasSuffix(got, want) || strings.Contains(got, "--push") || strings.Contains(got, "--config") {
		t.Errorf("docker calls\n%s\nwant last\n%s", got, want)
	}
	if !strings.Contains(stdout.String(), "Docker keeps one platform locally only") {
		t.Errorf("stdout %s", stdout)
	}
	// One platform is loaded into local Docker.
	*calls = nil
	stdout.Reset()
	if code := runStack(context.Background(), env, []string{"build", "--platform", "linux/arm64", "web"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if got := joinCalls(*calls); !strings.HasSuffix(got, "--set web.platform=linux/arm64 --set web.output=type=docker web") {
		t.Errorf("docker calls\n%s", got)
	}
	if code := runStack(context.Background(), env, []string{"build", "db"}); code != 1 || !strings.Contains(stderr.String(), "db is not a service with build:") {
		t.Errorf("exit %d: %s", code, stderr)
	}
	if len(fake.pushed) != 0 {
		t.Error("saved")
	}
}

func TestStackPushMakesAPlainHTTPBuilderForAPrivateRegistry(t *testing.T) {
	env, _, stderr, _, calls := stackEnv(t, shopConfig)
	store, _ := registry.UserStore()
	if err := store.Put(registry.Account{Host: "192.168.1.20:5000", Namespace: "acme", Access: "stack", Token: "rgt_x"}); err != nil {
		t.Fatal(err)
	}
	old := buildkitdConfig
	t.Cleanup(func() { buildkitdConfig = old })
	var configured string
	buildkitdConfig = func(host string) (string, error) { configured = host; return "/cfg.toml", nil }
	inner := dockerOutput
	dockerOutput = func(ctx context.Context, e *Env, environ []string, args ...string) ([]byte, error) {
		if args[0] == "buildx" {
			*calls = append(*calls, args)
			return nil, errors.New("no builder")
		}
		return inner(ctx, e, environ, args...)
	}
	if code := runStack(context.Background(), env, []string{"push", "--registry", "192.168.1.20:5000"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	got := joinCalls(*calls)
	if configured != "192.168.1.20:5000" ||
		!strings.Contains(got, "buildx create --name meteorcli-192-168-1-20-5000 --driver docker-container --driver-opt network=host --buildkitd-config /cfg.toml") ||
		!strings.Contains(got, "--builder meteorcli-192-168-1-20-5000") {
		t.Errorf("configured %q, docker calls\n%s", configured, got)
	}
}

func TestBakeInputKeepsOnlyBuilds(t *testing.T) {
	got, err := bakeInput([]byte(`{"name":"s","secrets":{"npm":{"file":"/n"}},"services":{
	 "web":{"build":{"context":"/w","args":{"V":"${TAG}"},"x-bake":{"output":["type=registry"]}},"image":"web:${TAG}","environment":{"DB":"${DB_PASSWORD:?set it}"}},
	 "db":{"image":"postgres:16"}}}`))
	want := `{"secrets":{"npm":{"file":"/n"}},"services":{"web":{"build":{"context":"/w","args":{"V":"${TAG}"},"x-bake":{"output":["type=registry"]}},"image":"web:${TAG}"}}}`
	if err != nil || string(got) != want {
		t.Errorf("%s, %v\nwant %s", got, err, want)
	}
}

func TestStackBuildWithNothingToBuild(t *testing.T) {
	env, stdout, stderr, _, calls := stackEnv(t, `{"name":"s","services":{"db":{"image":"postgres:16"}}}`)
	if code := runStack(context.Background(), env, []string{"build"}); code != 0 {
		t.Fatalf("exit %d: %s", code, stderr)
	}
	if len(*calls) != 1 || !strings.Contains(stdout.String(), "Nothing to build") {
		t.Errorf("calls %s stdout %s", joinCalls(*calls), stdout)
	}
}

func TestBuildFailureExplainsEmulation(t *testing.T) {
	err := buildFailed(errors.New("exec format error"), []string{"linux/arm64", "linux/amd64", "linux/riscv64"})
	if goruntime.GOARCH == "amd64" && (!strings.Contains(err.Error(), "tonistiigi/binfmt --install arm64,riscv64") || !strings.Contains(err.Error(), "exec format error")) {
		t.Errorf("%v", err)
	}
	if got := buildFailed(errors.New("x"), []string{"linux/" + goruntime.GOARCH}); got.Error() != "x" {
		t.Errorf("%v", got)
	}
}

func TestPlatformList(t *testing.T) {
	if got, _ := platformList(""); strings.Join(got, ",") != defaultPlatforms {
		t.Errorf("default %v", got)
	}
	if got, err := platformList("linux/arm64, linux/arm64,linux/arm/v7"); err != nil || strings.Join(got, ",") != "linux/arm64,linux/arm/v7" {
		t.Errorf("%v %v", got, err)
	}
	for _, bad := range []string{"arm64", "linux/", "linux/arm64;rm"} {
		if _, err := platformList(bad); err == nil {
			t.Errorf("%q accepted", bad)
		}
	}
}
