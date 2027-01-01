package stackfile

import (
	"encoding/json"
	"os"
	"reflect"
	"strings"
	"testing"
)

func read(t *testing.T, dir string, env map[string]string) Project {
	t.Helper()
	data, err := os.ReadFile("testdata/camera.json")
	if err != nil {
		t.Fatal(err)
	}
	p, err := Read(data, dir, func(k string) (string, bool) { v, ok := env[k]; return v, ok })
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func asJSON(t *testing.T, v any) string {
	t.Helper()
	data, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// testdata/camera.json is `docker compose config --format json --no-interpolate`
// of a real Compose file (paths rewritten to /work/camera).
func TestReadsARealComposeConfig(t *testing.T) {
	p := read(t, "/elsewhere", nil)
	if p.Name != "camera" || len(p.Services) != 2 {
		t.Fatalf("%+v", p)
	}
	app, broker := p.Services[0], p.Services[1]
	want := map[string]any{
		"name":        "camera-app",
		"image":       "camera-app:1.4",
		"command":     []string{"serve", "--port", "80"},
		"environment": map[string]string{"DB_PASSWORD": "${DB_PASSWORD}", "FROM_SHELL": "${FROM_SHELL}", "MQTT_HOST": "mqtt-bridge"},
		"ports":       []string{"8080:80", "127.0.0.1:9000:9000/udp"},
		"expose":      []string{"5000"},
		"volumes":     []string{"frames:/var/lib/frames"},
		"binds":       []string{"/opt/models:/models:ro", "/work/camera/local:/x"},
		"depends_on":  map[string]string{"mqtt-bridge": "service_healthy"},
		"restart":     "on-failure",
		"resources":   map[string]any{"memory_mb": int64(256), "cpu_millis": 500},
		"networks":    []string{"backend"},
		"devices":     []string{"/dev/video0"},
	}
	if asJSON(t, app) != asJSON(t, want) {
		t.Errorf("camera-app\n got %s\nwant %s", asJSON(t, app), asJSON(t, want))
	}
	wantBroker := map[string]any{
		"name":    "mqtt-bridge",
		"image":   "eclipse-mosquitto:2.0",
		"expose":  []string{"1883"},
		"restart": "always",
		"healthcheck": map[string]any{
			"test":             []string{"CMD", "mosquitto_sub", "-t", "$$SYS/#", "-C", "1"},
			"interval_seconds": 10, "timeout_seconds": 5, "start_period_seconds": 90, "retries": 3,
		},
		"resources": map[string]any{"memory_mb": int64(64)},
		"networks":  []string{"backend"},
	}
	if asJSON(t, broker) != asJSON(t, wantBroker) {
		t.Errorf("mqtt-bridge\n got %s\nwant %s", asJSON(t, broker), asJSON(t, wantBroker))
	}
	if !reflect.DeepEqual(p.Builds, []Build{{Service: "camera-app", Image: "camera-app:1.4", Explicit: true}}) {
		t.Errorf("builds %+v", p.Builds)
	}
	if !reflect.DeepEqual(p.References, []string{"DB_PASSWORD", "FROM_SHELL"}) {
		t.Errorf("references %v", p.References)
	}
	joined := strings.Join(p.Warnings, "\n")
	for _, w := range []string{"env_file left out", "container_name left out", "port 5000 has no host port",
		"restart on-failure:3: the retry limit is left out"} {
		if !strings.Contains(joined, w) {
			t.Errorf("no warning %q in\n%s", w, joined)
		}
	}
}

func TestImageTagsComeFromTheEnvironment(t *testing.T) {
	p := read(t, "/elsewhere", map[string]string{"TAG": "2.0"})
	if p.Services[0]["image"] != "camera-app:2.0" || p.Builds[0].Image != "camera-app:2.0" {
		t.Errorf("%v", p.Services[0]["image"])
	}
}

func TestBindsIntoTheProjectBecomeStackFiles(t *testing.T) {
	data, _ := os.ReadFile("testdata/camera.json")
	p, err := Read(data, "/work/camera", func(string) (string, bool) { return "", false })
	if err != nil {
		t.Fatal(err)
	}
	if len(p.Files) != 1 || p.Files[0] != "local" {
		t.Fatalf("files = %v", p.Files)
	}
	var mounts []string
	for _, s := range p.Services {
		if f, ok := s["files"].([]string); ok {
			mounts = append(mounts, f...)
		}
	}
	if len(mounts) != 1 || !strings.HasPrefix(mounts[0], "./local:") {
		t.Fatalf("file mounts = %v", mounts)
	}
	_, err = Read([]byte(`{"name":"s","services":{"a":{"image":"a","volumes":[{"type":"bind","source":"/work/s","target":"/app"}]}}}`),
		"/work/s", func(string) (string, bool) { return "", false })
	if err == nil || !strings.Contains(err.Error(), "whole project folder") {
		t.Fatalf("whole folder: %v", err)
	}
}

func TestVolumeSettingsALocalVolumeCannotKeepAreReported(t *testing.T) {
	p, err := Read([]byte(`{"name":"s","services":{"a":{"image":"a"}},"volumes":{
	 "pg":{"name":"s_pg"},"ext":{"external":true,"name":"ext"},"named":{"name":"shared"},"drv":{"driver":"local","driver_opts":{"type":"nfs"},"name":"s_drv"}}}`),
		"", func(string) (string, bool) { return "", false })
	if err != nil {
		t.Fatal(err)
	}
	want := []string{
		"volume drv: driver, driver_opts left out: devices make it as a volume of the stack's own",
		"volume ext: external left out: devices make it as a volume of the stack's own",
		"volume named: name shared left out: devices make it as a volume of the stack's own",
	}
	if !reflect.DeepEqual(p.Warnings, want) {
		t.Errorf("warnings\n%s", strings.Join(p.Warnings, "\n"))
	}
}

func TestNestedImageVariablesAreNotHalfFilledIn(t *testing.T) {
	_, err := Read([]byte(`{"services":{"a":{"image":"a:${TAG:-${DEF}}"}}}`), "",
		func(name string) (string, bool) { return "1", name == "TAG" })
	if err == nil || !strings.Contains(err.Error(), "not nested") {
		t.Errorf("err = %v", err)
	}
}

func TestSmallComposeFiles(t *testing.T) {
	cases := map[string]struct {
		json, want, err string
	}{
		"build without image": {
			json: `{"name":"shop","services":{"web":{"build":{"context":"."},"healthcheck":{"test":"curl -f localhost","interval":"500ms"}}}}`,
			want: `[{"healthcheck":{"interval_seconds":1,"test":["CMD-SHELL","curl -f localhost"]},"image":"shop-web","name":"web","restart":"no"}]`,
		},
		"host network and privileged": {
			json: `{"services":{"agent":{"image":"a:1","network_mode":"host","privileged":true,"environment":["A=1","B"],"depends_on":["db"]},"db":{"image":"pg:16"}}}`,
			want: `[{"depends_on":{"db":"service_started"},"environment":{"A":"1","B":"${B}"},"image":"a:1","name":"agent","network_mode":"host","privileged":true,"restart":"no"},{"image":"pg:16","name":"db","restart":"no"}]`,
		},
		"empty entrypoint and command, little shared memory": {
			json: `{"services":{"a":{"image":"a:1","entrypoint":[],"command":[],"shm_size":"524288"}}}`,
			want: `[{"command":[],"entrypoint":[],"image":"a:1","name":"a","restart":"no","shm_size_mb":1}]`,
		},
		"entrypoint and shared memory": {
			json: `{"services":{"nvr":{"image":"nvr:1","entrypoint":["sh"],"command":"/start.sh","shm_size":"256m"}}}`,
			want: `[{"command":["/start.sh"],"entrypoint":["sh"],"image":"nvr:1","name":"nvr","restart":"no","shm_size_mb":256}]`,
		},
		"disabled healthcheck": {
			json: `{"services":{"a":{"image":"a","healthcheck":{"disable":true},"cpus":1.5,"mem_limit":"1g"}}}`,
			want: `[{"healthcheck":{"test":["NONE"]},"image":"a","name":"a","resources":{"cpu_millis":1500,"memory_mb":1024},"restart":"no"}]`,
		},
		"no image":         {json: `{"services":{"a":{"command":["x"]}}}`, err: "neither image nor build"},
		"unset image var":  {json: `{"services":{"a":{"image":"a:${TAG}"}}}`, err: "variable that is not set"},
		"bridge mode":      {json: `{"services":{"a":{"image":"a","network_mode":"none"}}}`, err: "only host"},
		"bad name":         {json: `{"services":{"A b":{"image":"a"}}}`, err: "lower-case"},
		"no services":      {json: `{"services":{}}`, err: "no services"},
		"bad restart":      {json: `{"services":{"a":{"image":"a","restart":"sometimes"}}}`, err: "restart"},
		"bad memory":       {json: `{"services":{"a":{"image":"a","mem_limit":"lots"}}}`, err: "memory"},
		"short volume":     {json: `{"services":{"a":{"image":"a","volumes":["x:/y"]}}}`, err: "unexpected"},
		"not compose json": {json: `services: {}`, err: "reading docker compose config"},
		"unbraced var":     {json: `{"services":{"a":{"image":"a:$TAG"}}}`, err: "without braces"},
		"nested var":       {json: `{"services":{"a":{"image":"a:${TAG:-${DEF}}"}}}`, err: "not set"},
	}
	for name, c := range cases {
		p, err := Read([]byte(c.json), "", func(string) (string, bool) { return "", false })
		if c.err != "" {
			if err == nil || !strings.Contains(err.Error(), c.err) {
				t.Errorf("%s: err = %v", name, err)
			}
			continue
		}
		if err != nil {
			t.Errorf("%s: %v", name, err)
			continue
		}
		if got := asJSON(t, p.Services); got != c.want {
			t.Errorf("%s\n got %s\nwant %s", name, got, c.want)
		}
	}
}

func TestAnonymousVolumesAndTopLevelSecretsAreReported(t *testing.T) {
	p, err := Read([]byte(`{"secrets":{"s":{}},"services":{"a":{"image":"a","volumes":[{"type":"volume","target":"/data"},{"type":"tmpfs","target":"/tmp"}]}}}`), "", func(string) (string, bool) { return "", false })
	if err != nil {
		t.Fatal(err)
	}
	joined := strings.Join(p.Warnings, "\n")
	for _, w := range []string{"anonymous volume /data", "tmpfs /tmp", "top-level secrets"} {
		if !strings.Contains(joined, w) {
			t.Errorf("no warning %q in\n%s", w, joined)
		}
	}
	if _, ok := p.Services[0]["volumes"]; ok {
		t.Error("anonymous volume kept")
	}
}

func TestNetworkAliasesAreReported(t *testing.T) {
	p, err := Read([]byte(`{"services":{"api":{"image":"a","networks":{"back":{"aliases":["api2"]},"front":{}}},"web":{"image":"w","networks":{"front":null}}}}`), "", func(string) (string, bool) { return "", false })
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(p.Warnings, "\n"); got != "api: networks.back.aliases left out (a stack attaches services to networks by name only)" {
		t.Errorf("warnings %q", got)
	}
	if got := asJSON(t, p.Services[0]["networks"]); got != `["back","front"]` {
		t.Errorf("networks %s", got)
	}
}

func TestExpandTellsUnsetFromEmpty(t *testing.T) {
	env := map[string]string{"EMPTY": "", "SET": "x"}
	lookup := func(k string) (string, bool) { v, ok := env[k]; return v, ok }
	for in, want := range map[string]string{
		"${SET}": "x", "${EMPTY}": "", "${UNSET}": "${UNSET}",
		"${SET-d}": "x", "${EMPTY-d}": "", "${UNSET-d}": "d",
		"${SET:-d}": "x", "${EMPTY:-d}": "d", "${UNSET:-d}": "d",
		"${EMPTY?e}": "", "${UNSET?e}": "${UNSET?e}", "${EMPTY:?e}": "${EMPTY:?e}", "${SET:?e}": "x",
	} {
		if got := expand(in, lookup); got != want {
			t.Errorf("%s = %q, want %q", in, got, want)
		}
	}
}
