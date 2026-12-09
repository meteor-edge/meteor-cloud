package compose

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/deploy/runtime"
	"meteorcloud/meteorcli/internal/helper"
)

// bundleSpec is spec.files for the given files, as the server signs it.
func bundleSpec(files map[string]string) runtime.Spec {
	var list []any
	for path, body := range files {
		sum := sha256.Sum256([]byte(body))
		list = append(list, map[string]any{"path": path, "size_bytes": float64(len(body)), "sha256": hex.EncodeToString(sum[:])})
	}
	return runtime.Spec{"files": list}
}

func bundle(t *testing.T, compose string, files map[string]string) (string, runtime.Spec) {
	t.Helper()
	all := map[string]string{"compose.yaml": compose}
	for k, v := range files {
		all[k] = v
	}
	return zipOf(t, all, ""), bundleSpec(files)
}

func mustFiles(t *testing.T, spec runtime.Spec) []bundleFile {
	t.Helper()
	files, ok, err := bundleFiles(spec)
	if err != nil || !ok {
		t.Fatalf("bundleFiles: %v %v", ok, err)
	}
	return files
}

// up materializes a bundle and records it as brought up, as Apply does after
// a successful compose up.
func up(t *testing.T, art, dir string, spec runtime.Spec) string {
	t.Helper()
	link, err := materializeRelease(art, dir, mustFiles(t, spec))
	if err != nil {
		t.Fatal(err)
	}
	id := currentRelease(link)
	if err := releaseUp(dir, id); err != nil {
		t.Fatal(err)
	}
	return id
}

func read(t *testing.T, path string) string {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func TestReleaseIsUnpackedVerifiedAndLinked(t *testing.T) {
	dir := t.TempDir()
	art, spec := bundle(t, "services: {}\n", map[string]string{"nginx/nginx.conf": "v1", "html/index.html": "<h1>"})
	link, err := materializeRelease(art, dir, mustFiles(t, spec))
	if err != nil || link != filepath.Join(dir, "compose.yaml") {
		t.Fatalf("materializeRelease = %q, %v", link, err)
	}
	id := currentRelease(link)
	if id == "" || read(t, link) != "services: {}\n" {
		t.Fatalf("link not to a release: %q", id)
	}
	conf := filepath.Join(dir, releasesDir, id, "nginx", "nginx.conf")
	if read(t, conf) != "v1" {
		t.Fatal("file not unpacked into the release")
	}
	st, _ := os.Stat(conf)
	dst, _ := os.Stat(filepath.Dir(conf))
	if st.Mode().Perm() != 0o644 || dst.Mode().Perm() != 0o755 {
		t.Fatalf("modes %v %v: containers that do not run as root must read them", st.Mode(), dst.Mode())
	}
	// Applying the same version again keeps the release.
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil || currentRelease(link) != id {
		t.Fatalf("again: %v", err)
	}
}

func TestANewReleaseKeepsThePreviousOneAndRollsBack(t *testing.T) {
	dir := t.TempDir()
	art1, spec1 := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"app.conf": "two"})
	art3, spec3 := bundle(t, "v: 3\n", map[string]string{"app.conf": "three"})
	first := up(t, art1, dir, spec1)
	second := up(t, art2, dir, spec2)
	if second == first || read(t, filepath.Join(dir, releasesDir, first, "app.conf")) != "one" {
		t.Fatal("the previous release must stay for a rollback")
	}
	// Rollback: the earlier version is applied again and reuses its release.
	if up(t, art1, dir, spec1) != first {
		t.Fatal("rollback did not reuse the earlier release")
	}
	up(t, art3, dir, spec3)
	if names := releaseNames(dir); len(names) != 2 || !strings.Contains(strings.Join(names, ","), first) {
		t.Fatalf("releases kept %v: want the current and the one before (%s)", names, first)
	}
}

func releaseNames(dir string) []string {
	entries, _ := os.ReadDir(filepath.Join(dir, releasesDir))
	var names []string
	for _, e := range entries {
		if e.IsDir() {
			names = append(names, e.Name())
		}
	}
	return names
}

// Nothing is pruned before compose up succeeds: the services may still mount
// any release, whatever compose.yaml points at after a failed update.
func TestReleasesArePrunedOnlyAfterASuccessfulUp(t *testing.T) {
	dir := t.TempDir()
	art1, spec1 := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"app.conf": "two"})
	art3, spec3 := bundle(t, "v: 3\n", map[string]string{"app.conf": "three"})
	running := up(t, art1, dir, spec1)
	// A plain update whose up fails: its link replaced the release link.
	plain := filepath.Join(t.TempDir(), "plain")
	_ = os.WriteFile(plain, []byte("plain: 1\n"), 0o600)
	if _, err := materialize(plain, dir); err != nil {
		t.Fatal(err)
	}
	// Then a bundle whose up fails too, then one that comes up.
	if _, err := materializeRelease(art2, dir, mustFiles(t, spec2)); err != nil {
		t.Fatal(err)
	}
	if _, err := materializeRelease(art3, dir, mustFiles(t, spec3)); err != nil {
		t.Fatal(err)
	}
	if len(releaseNames(dir)) != 3 {
		t.Fatalf("releases pruned before an up succeeded: %v", releaseNames(dir))
	}
	third := up(t, art3, dir, spec3)
	names := strings.Join(releaseNames(dir), ",")
	if !strings.Contains(names, running) || !strings.Contains(names, third) || len(releaseNames(dir)) != 2 {
		t.Fatalf("after up: kept %s, want the new release and the one that ran (%s)", names, running)
	}
	// A plain file brought up needs no release.
	if _, err := materialize(plain, dir); err != nil {
		t.Fatal(err)
	}
	if err := releaseUp(dir, ""); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, releasesDir)); !os.IsNotExist(err) {
		t.Fatal("releases kept after a plain file came up")
	}
}

func TestABadBundleLeavesTheRunningReleaseAlone(t *testing.T) {
	dir := t.TempDir()
	good, spec := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	link := filepath.Join(dir, "compose.yaml")
	if _, err := materializeRelease(good, dir, mustFiles(t, spec)); err != nil {
		t.Fatal(err)
	}
	running := currentRelease(link)
	for _, c := range []struct {
		name  string
		art   string
		files map[string]string // what spec.files says
		want  string
	}{
		{"changed file", zipOf(t, map[string]string{"compose.yaml": "v: 2\n", "app.conf": "tampered"}, ""),
			map[string]string{"app.conf": "two"}, "Stack bundle file app.conf does not match its signed checksum."},
		{"extra file", zipOf(t, map[string]string{"compose.yaml": "v: 2\n", "app.conf": "two", "evil.sh": "x"}, ""),
			map[string]string{"app.conf": "two"}, "Stack bundle file evil.sh is not in the signed file list."},
		{"missing file", zipOf(t, map[string]string{"compose.yaml": "v: 2\n"}, ""),
			map[string]string{"app.conf": "two"}, "Stack bundle is missing 1 of its files."},
		{"link instead of file", zipOf(t, map[string]string{"compose.yaml": "v: 2\n"}, "app.conf"),
			map[string]string{"app.conf": "/etc/shadow"}, "Stack bundle is missing 1 of its files."},
		{"zip slip", zipOf(t, map[string]string{"compose.yaml": "v: 2\n", "../../evil": "x"}, ""),
			map[string]string{"app.conf": "two"}, `Compose zip entry "../../evil" is outside the bundle.`},
		{"no compose file", zipOf(t, map[string]string{"app.conf": "two"}, ""),
			map[string]string{"app.conf": "two"}, "Stack bundle has no compose.yaml."},
	} {
		t.Run(c.name, func(t *testing.T) {
			_, err := materializeRelease(c.art, dir, mustFiles(t, bundleSpec(c.files)))
			if err == nil || err.Error() != c.want {
				t.Fatalf("err = %v, want %q", err, c.want)
			}
			if currentRelease(link) != running || read(t, link) != "v: 1\n" {
				t.Fatal("the running release changed")
			}
			if _, err := os.Stat(filepath.Join(dir, "..", "evil")); err == nil {
				t.Fatal("zip slip wrote outside")
			}
			entries, _ := os.ReadDir(filepath.Join(dir, releasesDir))
			for _, e := range entries {
				if strings.HasPrefix(e.Name(), ".unpack-") {
					t.Fatal("temporary directory left behind")
				}
			}
		})
	}
}

func TestATamperedReleaseIsUnpackedAgain(t *testing.T) {
	dir := t.TempDir()
	art, spec := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	link := filepath.Join(dir, "compose.yaml")
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil {
		t.Fatal(err)
	}
	conf := filepath.Join(dir, releasesDir, currentRelease(link), "app.conf")
	_ = os.WriteFile(conf, []byte("changed on the device"), 0o644)
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil || read(t, conf) != "one" {
		t.Fatalf("not restored: %v", err)
	}
	// The compose file is checked against the bundle too.
	_ = os.WriteFile(filepath.Join(filepath.Dir(conf), "compose.yaml"), []byte("v: evil\n"), 0o644)
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil || read(t, link) != "v: 1\n" {
		t.Fatalf("compose not restored: %v", err)
	}
}

func TestBundlesAndPlainFilesReplaceEachOther(t *testing.T) {
	dir := t.TempDir()
	plain := filepath.Join(t.TempDir(), "plain")
	_ = os.WriteFile(plain, []byte("plain: 1\n"), 0o600)
	art, spec := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	link := filepath.Join(dir, "compose.yaml")
	// An uploaded release left docker-compose.yml: the bundle's link must win.
	_ = os.WriteFile(filepath.Join(dir, "docker-compose.yml"), []byte("old"), 0o600)
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "docker-compose.yml")); !os.IsNotExist(err) {
		t.Fatal("an older compose file would be picked over the release")
	}
	if _, err := materialize(plain, dir); err != nil || read(t, link) != "plain: 1\n" {
		t.Fatalf("plain after bundle: %v", err)
	}
	if st, _ := os.Lstat(link); st.Mode()&os.ModeSymlink != 0 {
		t.Fatal("compose.yaml still a link")
	}
	// The bundle's files stay until the next bundle prunes them: services
	// may mount them until the plain version is up.
	if _, err := os.Stat(filepath.Join(dir, releasesDir)); err != nil {
		t.Fatal("releases of the bundle removed before the plain version is up")
	}
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"app.conf": "two"})
	up(t, art2, dir, spec2)
	if names := releaseNames(dir); len(names) != 1 {
		t.Fatalf("old releases not pruned once the next bundle is up: %v", names)
	}
}

func TestBadFileEntriesAreRefused(t *testing.T) {
	for _, spec := range []runtime.Spec{
		{"files": []any{map[string]any{"path": "a", "sha256": "short", "size_bytes": float64(1)}}},
		{"files": []any{map[string]any{"sha256": strings.Repeat("a", 64), "size_bytes": float64(1)}}},
		{"files": []any{"nope"}},
		{"files": []any{map[string]any{"path": "a", "sha256": strings.Repeat("a", 64), "size_bytes": json.Number("x")}}},
		{"files": []any{map[string]any{"path": "a", "sha256": strings.Repeat("a", 64), "size_bytes": json.Number("1.5")}}},
	} {
		if _, ok, err := bundleFiles(spec); !ok || err == nil {
			t.Errorf("%v: ok=%v err=%v", spec, ok, err)
		}
	}
	// The server's spec is decoded with UseNumber: sizes arrive as json.Number.
	files, ok, err := bundleFiles(runtime.Spec{"files": []any{
		map[string]any{"path": "a", "sha256": strings.Repeat("A", 64), "size_bytes": json.Number("12")},
	}})
	if !ok || err != nil || len(files) != 1 || files[0].Size != 12 || files[0].SHA256 != strings.Repeat("a", 64) {
		t.Errorf("json.Number size: files=%v ok=%v err=%v", files, ok, err)
	}
	if _, ok, _ := bundleFiles(runtime.Spec{}); ok {
		t.Error("no files is not a bundle")
	}
}

// Apply with a bundle: compose runs on the link (the helper resolves it into
// the release); a failed up returns the error so the cycle rolls back, and the
// rollback's apply reuses the earlier release.
func TestApplyBundleThenRollback(t *testing.T) {
	root := t.TempDir()
	h := &scripted{out: map[string]helper.DockerOutput{
		"compose.up": {OK: true}, "compose.ps": {OK: true, Output: `{"Service":"web","State":"running"}`},
	}}
	r := Runtime{Helper: h, Dir: root}
	art1, spec1 := bundle(t, "v: 1\n", map[string]string{"nginx.conf": "one"})
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"nginx.conf": "two"})
	w := func(art string, spec runtime.Spec) runtime.Workload {
		spec["project_name"] = "web"
		return runtime.Workload{Key: "web", Spec: spec, Artifact: art}
	}
	if _, err := r.Apply(context.Background(), w(art1, spec1)); err != nil {
		t.Fatal(err)
	}
	var req helper.ComposeRequest
	_ = json.Unmarshal(h.params["compose.up"], &req)
	link := filepath.Join(root, "web", "compose.yaml")
	if req.File != link {
		t.Fatalf("compose.up file %q", req.File)
	}
	first := currentRelease(link)
	h.out["compose.up"] = helper.DockerOutput{OK: false, Output: "nginx: [emerg] bad config"}
	if _, err := r.Apply(context.Background(), w(art2, spec2)); err == nil || !strings.Contains(err.Error(), "bad config") {
		t.Fatalf("failed up: %v", err)
	}
	h.out["compose.up"] = helper.DockerOutput{OK: true}
	if _, err := r.Apply(context.Background(), w(art1, spec1)); err != nil {
		t.Fatal(err)
	}
	if currentRelease(link) != first || read(t, filepath.Join(root, "web", releasesDir, first, "nginx.conf")) != "one" {
		t.Fatal("rollback did not bring the earlier release back")
	}
}

func TestReapplyingTheCurrentReleaseKeepsTheOneBefore(t *testing.T) {
	dir := t.TempDir()
	art1, spec1 := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"app.conf": "two"})
	first := up(t, art1, dir, spec1)
	for i := 0; i < 2; i++ {
		up(t, art2, dir, spec2)
	}
	if _, err := os.Stat(filepath.Join(dir, releasesDir, first)); err != nil {
		t.Fatal("the release before was removed by applying the current one again")
	}
}

func TestAFailedPlainUpdateKeepsTheReleaseFiles(t *testing.T) {
	dir := t.TempDir()
	art, spec := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil {
		t.Fatal(err)
	}
	id := currentRelease(filepath.Join(dir, "compose.yaml"))
	// A legacy zip without a compose file fails after the old link is gone.
	broken := filepath.Join(t.TempDir(), "broken.zip")
	f, _ := os.Create(broken)
	zw := zip.NewWriter(f)
	w, _ := zw.Create("readme.txt")
	_, _ = w.Write([]byte("no compose here"))
	_ = zw.Close()
	_ = f.Close()
	if _, err := materialize(broken, dir); err == nil {
		t.Fatal("a zip without a compose file was accepted")
	}
	if read(t, filepath.Join(dir, releasesDir, id, "app.conf")) != "one" {
		t.Fatal("the running release's files were removed by a failed update")
	}
	if _, err := materialize(filepath.Join(t.TempDir(), "missing"), dir); err == nil {
		t.Fatal("a missing artifact was accepted")
	}
	if read(t, filepath.Join(dir, releasesDir, id, "app.conf")) != "one" {
		t.Fatal("the running release's files were removed by a missing artifact")
	}
}

func TestALegacyZipCannotWriteIntoReleases(t *testing.T) {
	dir := t.TempDir()
	art, spec := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	if _, err := materializeRelease(art, dir, mustFiles(t, spec)); err != nil {
		t.Fatal(err)
	}
	id := currentRelease(filepath.Join(dir, "compose.yaml"))
	for _, name := range []string{"releases", "releases/" + id + "/app.conf", "./releases/x"} {
		legacy := filepath.Join(t.TempDir(), "legacy.zip")
		f, _ := os.Create(legacy)
		zw := zip.NewWriter(f)
		w, _ := zw.Create(name)
		_, _ = w.Write([]byte("clobber"))
		w, _ = zw.Create("compose.yaml")
		_, _ = w.Write([]byte("v: 9\n"))
		_ = zw.Close()
		_ = f.Close()
		if _, err := materialize(legacy, dir); err == nil || !strings.Contains(err.Error(), "reserved") {
			t.Fatalf("%s: got %v, want a refusal", name, err)
		}
		if read(t, filepath.Join(dir, releasesDir, id, "app.conf")) != "one" {
			t.Fatalf("%s: the running release was changed", name)
		}
	}
}

func TestALegacyZipCannotChangeTheRunningMarker(t *testing.T) {
	dir := t.TempDir()
	art1, spec1 := bundle(t, "v: 1\n", map[string]string{"app.conf": "one"})
	art2, spec2 := bundle(t, "v: 2\n", map[string]string{"app.conf": "two"})
	art3, spec3 := bundle(t, "v: 3\n", map[string]string{"app.conf": "three"})
	up(t, art1, dir, spec1)
	running := up(t, art2, dir, spec2)
	legacy := filepath.Join(t.TempDir(), "legacy.zip")
	f, _ := os.Create(legacy)
	zw := zip.NewWriter(f)
	w, _ := zw.Create("releases/" + runningMarker)
	_, _ = w.Write([]byte("bogus\n"))
	_ = zw.Close()
	_ = f.Close()
	if _, err := materialize(legacy, dir); err == nil {
		t.Fatal("a zip writing the running marker was accepted")
	}
	up(t, art3, dir, spec3)
	if names := strings.Join(releaseNames(dir), ","); !strings.Contains(names, running) {
		t.Fatalf("the release that ran (%s) was pruned: kept %s", running, names)
	}
}
