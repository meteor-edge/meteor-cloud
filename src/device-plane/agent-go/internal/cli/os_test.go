package cli

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/osengine"
)

func osEnv(t *testing.T, image string) (*Env, *strings.Builder) {
	t.Helper()
	root := t.TempDir()
	if image != "" {
		p := filepath.Join(root, osengine.ImageFile)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(image), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	var out strings.Builder
	return &Env{Stdout: &out, Stderr: &strings.Builder{}, Paths: config.DefaultPaths(root), Getenv: func(string) string { return "" }}, &out
}

func TestOSStatusOnAStockDevice(t *testing.T) {
	e, out := osEnv(t, "")
	if code := runOS(context.Background(), e, []string{"status"}); code != 0 || !strings.Contains(out.String(), "not an A/B device") {
		t.Errorf("code %d, output %q", code, out)
	}
}

func TestOSStatusOnAnABDevice(t *testing.T) {
	e, out := osEnv(t, `{"engine":"mender","artifact_name":"meteor-os-1","version":"1.0"}`)
	if code := runOS(context.Background(), e, []string{"status"}); code != 0 || !strings.Contains(out.String(), "OS engine:   mender") ||
		!strings.Contains(out.String(), "meteor-os-1 1.0") {
		t.Errorf("code %d, output %q", code, out)
	}
}

func TestOSExecAnswersOneJSONLine(t *testing.T) {
	for name, tc := range map[string]struct{ image, stdin, wantErr string }{
		"bad request":  {`{"engine":"mender","artifact_name":"a"}`, `{"op":"state","extra":1}`, "request:"},
		"no image":     {"", `{"op":"state"}`, "os-image.json"},
		"unknown op":   {`{"engine":"mender","artifact_name":"a"}`, `{"op":"format"}`, "op"},
		"wrong source": {`{"engine":"kairos","artifact_name":"a"}`, `{"op":"install","source":{"file":"/x","sha256":"` + strings.Repeat("a", 64) + `"}}`, "source"},
	} {
		e, out := osEnv(t, tc.image)
		if code := osExec(context.Background(), e, strings.NewReader(tc.stdin)); code != 0 {
			t.Errorf("%s: exit %d", name, code)
		}
		var resp osengine.Response
		if err := json.Unmarshal([]byte(strings.TrimSpace(out.String())), &resp); err != nil {
			t.Fatalf("%s: output %q: %v", name, out, err)
		}
		if resp.OK || !strings.Contains(resp.Error, tc.wantErr) {
			t.Errorf("%s: response %+v", name, resp)
		}
	}
}

func TestOSUsage(t *testing.T) {
	e, _ := osEnv(t, "")
	if runOS(context.Background(), e, nil) != 2 || runOS(context.Background(), e, []string{"nope"}) != 2 {
		t.Error("usage errors not reported")
	}
	if runOS(context.Background(), e, []string{"guard"}) != 0 {
		t.Error("the guard on a stock device must do nothing")
	}
}
