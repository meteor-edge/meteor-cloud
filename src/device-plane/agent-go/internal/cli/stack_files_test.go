package cli

import (
	"encoding/base64"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func writeTree(t *testing.T, dir, rel, body string) {
	t.Helper()
	p := filepath.Join(dir, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestStackFilesPacksMountedFilesAndFoldersMinusIgnored(t *testing.T) {
	dir := t.TempDir()
	writeTree(t, dir, "nginx/nginx.conf", "server {}")
	writeTree(t, dir, "html/index.html", "<h1>")
	writeTree(t, dir, "html/css/site.css", "body{}")
	writeTree(t, dir, "html/debug.log", "noise")
	writeTree(t, dir, "html/node_modules/x/y.js", "big")
	writeTree(t, dir, "html/keep.log", "wanted")
	writeTree(t, dir, "src/main.go", "not mounted")
	writeTree(t, dir, ".dockerignore", "**/*.log\n# comment\n")
	writeTree(t, dir, ".meteorignore", "html/node_modules\n!html/keep.log\n")
	files, err := stackFiles(dir, []string{"nginx/nginx.conf", "html"})
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, f := range files {
		got = append(got, f.Path)
	}
	want := "html/css/site.css,html/index.html,html/keep.log,nginx/nginx.conf"
	if strings.Join(got, ",") != want {
		t.Fatalf("files = %v, want %s", got, want)
	}
	if b, _ := base64.StdEncoding.DecodeString(*files[3].ContentBase64); string(b) != "server {}" {
		t.Fatalf("content %q", b)
	}
}

func TestStackFilesRefusesLinksAndMissingSources(t *testing.T) {
	dir := t.TempDir()
	writeTree(t, dir, "conf/a.conf", "x")
	if err := os.Symlink("/etc/passwd", filepath.Join(dir, "conf", "passwd")); err != nil {
		t.Fatal(err)
	}
	if _, err := stackFiles(dir, []string{"conf"}); err == nil || !strings.Contains(err.Error(), "is a link") {
		t.Fatalf("link: %v", err)
	}
	if _, err := stackFiles(dir, []string{"nope.conf"}); err == nil || !strings.Contains(err.Error(), "mounted but missing") {
		t.Fatalf("missing: %v", err)
	}
}

func TestIgnorePatterns(t *testing.T) {
	rules := []ignoreRule{{pattern: "*.tmp"}, {pattern: "docs/**/draft*"}, {pattern: "build"}}
	for rel, want := range map[string]bool{
		"a.tmp": true, "x/a.tmp": false, "docs/a/b/draft1.md": true, "docs/draft.md": true,
		"build/out/bin": true, "src/build": false, "keep.txt": false,
	} {
		if got := ignored(rules, rel); got != want {
			t.Errorf("%s: %v, want %v", rel, got, want)
		}
	}
}

func TestKeptFilesKeepsEveryFile(t *testing.T) {
	got := keptFiles(map[string]any{"files": []any{map[string]any{"path": "a.conf"}, map[string]any{"path": "b/c"}}})
	if len(got) != 2 || !got[0].Keep || got[1].Path != "b/c" {
		t.Fatalf("%+v", got)
	}
}

func TestStackFilesRefusesLinkedFoldersAndIgnoredMounts(t *testing.T) {
	dir := t.TempDir()
	outside := t.TempDir()
	writeTree(t, outside, "token", "secret")
	if err := os.Symlink(outside, filepath.Join(dir, "config")); err != nil {
		t.Fatal(err)
	}
	if _, err := stackFiles(dir, []string{"config/token"}); err == nil || !strings.Contains(err.Error(), "./config is a link") {
		t.Fatalf("linked folder: %v", err)
	}
	writeTree(t, dir, "secrets.env", "A=1")
	writeTree(t, dir, ".meteorignore", "secrets.env\nhtml/cache\n!html/cache/keep.conf\n")
	if _, err := stackFiles(dir, []string{"secrets.env"}); err == nil || !strings.Contains(err.Error(), "leaves it out") {
		t.Fatalf("ignored mount: %v", err)
	}
	writeTree(t, dir, "html/cache/junk", "x")
	writeTree(t, dir, "html/cache/keep.conf", "y")
	writeTree(t, dir, "html/index.html", "z")
	files, err := stackFiles(dir, []string{"html"})
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, f := range files {
		got = append(got, f.Path)
	}
	if strings.Join(got, ",") != "html/cache/keep.conf,html/index.html" {
		t.Fatalf("files = %v", got)
	}
}

func TestStackFilesRefusesPathsOutsideTheProject(t *testing.T) {
	parent := t.TempDir()
	dir := filepath.Join(parent, "project")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(parent, "token"), []byte("secret"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, src := range []string{"../token", "a/../../token", "/etc/passwd", "..", "."} {
		if _, err := stackFiles(dir, []string{src}); err == nil || !strings.Contains(err.Error(), "inside the project") {
			t.Errorf("%q: got %v, want a refusal", src, err)
		}
	}
}
