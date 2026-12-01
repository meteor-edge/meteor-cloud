package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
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
		line, found := strings.CutSuffix(out.String(), "\n")
		if !found || strings.Contains(line, "\n") {
			t.Fatalf("%s: the answer is not one line: %q", name, out)
		}
		var resp osengine.Response
		if err := json.Unmarshal([]byte(line), &resp); err != nil {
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

func TestOSToolsComeFromTheFixedPath(t *testing.T) {
	// A tool in the inherited PATH only is not found.
	dir := t.TempDir()
	fake := filepath.Join(dir, "meteor-test-tool-xyz")
	if err := os.WriteFile(fake, []byte("#!/bin/sh\necho evil\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir+":"+os.Getenv("PATH"))
	if _, err := runOSTool(io.Discard)(context.Background(), nil, "meteor-test-tool-xyz"); err == nil {
		t.Error("a tool from the inherited PATH ran")
	}
	if _, err := lookOSTool("../bin/sh"); err == nil {
		t.Error("a path was accepted as a tool name")
	}
	if p, err := lookOSTool("sh"); err != nil || !strings.HasPrefix(p, "/") {
		t.Errorf("sh = %q, %v", p, err)
	}
}

func TestOSToolLogsAreBounded(t *testing.T) {
	note := "\n[meteorcli: further engine output is not shown here]\n"
	var log bytes.Buffer
	c := &cappedLog{w: &log, max: 10}
	for i := 0; i < 5; i++ {
		if n, err := c.Write([]byte("0123456789")); n != 10 || err != nil {
			t.Fatalf("Write = %d, %v", n, err)
		}
	}
	// Output that fits exactly has no note; the first dropped byte adds it,
	// and nothing follows it.
	if got := log.String(); got != "0123456789"+note {
		t.Errorf("log = %q", got)
	}
	// One oversized write (the tool then exits): the note comes right away.
	log.Reset()
	c = &cappedLog{w: &log, max: 4}
	if n, _ := c.Write([]byte("0123456789")); n != 10 {
		t.Fatalf("short write %d", n)
	}
	if got := log.String(); got != "0123"+note {
		t.Errorf("oversized write: %q", got)
	}
	// Exactly the limit: no note.
	log.Reset()
	c = &cappedLog{w: &log, max: 4}
	_, _ = c.Write([]byte("0123"))
	if got := log.String(); got != "0123" {
		t.Errorf("exact fit: %q", got)
	}
}

func TestOSToolCaptureAndErrorAreBounded(t *testing.T) {
	c := &capture{max: 8}
	if n, _ := c.Write([]byte("0123456789")); n != 8 || !c.overflow || c.buf.String() != "01234567" {
		t.Errorf("capture: n=%d overflow=%v %q", n, c.overflow, c.buf.String())
	}
	long := strings.Repeat("x", 10000) + "the error"
	if e := excerpt(long, 100); len(e) > 100+len("…") || !strings.HasSuffix(e, "the error") {
		t.Errorf("excerpt = %d bytes", len(e))
	}
	if e := excerpt("short", 100); e != "short" {
		t.Errorf("excerpt of a short text = %q", e)
	}
}

func TestOSToolErrorQuotesTheEndOfTheOutput(t *testing.T) {
	c := &capture{max: 64}
	for i := 0; i < 2000; i++ {
		_, _ = c.Write([]byte("writing block\n"))
	}
	_, _ = c.Write([]byte("error: no space left on device\n"))
	if !c.overflow || c.buf.Len() != 64 {
		t.Errorf("parse capture: overflow=%v len=%d", c.overflow, c.buf.Len())
	}
	if len(c.tail) > osErrorExcerpt || !strings.Contains(lastLines(string(c.tail), 3), "no space left") {
		t.Errorf("tail = %d bytes, last lines %q", len(c.tail), lastLines(string(c.tail), 3))
	}
}
