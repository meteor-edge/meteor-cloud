package helper

import (
	"archive/zip"
	"context"
	"errors"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"meteorcloud/meteorcli/internal/localrpc"
)

const bundleUnit = "[Service]\nExecStart=/opt/meteor/apps/demo/current/bin/run.sh\n"

type zipEntry struct {
	name string
	data string
	mode fs.FileMode
}

// writeZip writes entries to dir/name and returns the path.
func writeZip(t *testing.T, dir, name string, entries ...zipEntry) string {
	t.Helper()
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	for _, e := range entries {
		hdr := &zip.FileHeader{Name: e.name, Method: zip.Deflate}
		mode := e.mode
		if mode == 0 {
			mode = 0o644
		}
		hdr.SetMode(mode)
		w, err := zw.CreateHeader(hdr)
		if err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(e.data))
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, name)
	if err := os.WriteFile(path, buf.Bytes(), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func signed(path, data string, exec bool) UnitBundleFile {
	sum := sha256.Sum256([]byte(data))
	return UnitBundleFile{Path: path, Size: int64(len(data)), SHA256: hex.EncodeToString(sum[:]), Executable: exec}
}

// bundleHost is manageHost with an apps directory.
func bundleHost(t *testing.T) (Host, *[][]string) {
	t.Helper()
	h, calls, _ := manageHost(t)
	h.AppsDir = filepath.Join(filepath.Dir(h.ArtifactsDir), "apps")
	return h, calls
}

// demoBundle is version v of the demo bundle: a script and a config file.
func demoBundle(t *testing.T, h Host, v string) InstallBundleRequest {
	t.Helper()
	script := "#!/bin/sh\necho " + v + "\n"
	conf := "version=" + v + "\n"
	path := writeZip(t, h.ArtifactsDir, "art-"+v,
		zipEntry{name: "demo.service", data: bundleUnit},
		zipEntry{name: "bin/", mode: fs.ModeDir | 0o755},
		zipEntry{name: "bin/run.sh", data: script, mode: 0o755},
		zipEntry{name: "etc/app.conf", data: conf})
	return InstallBundleRequest{Name: "demo.service", Artifact: path,
		Files: []UnitBundleFile{signed("bin/run.sh", script, true), signed("etc/app.conf", conf, false)}}
}

func releases(t *testing.T, h Host) []string {
	t.Helper()
	entries, err := os.ReadDir(filepath.Join(h.AppsDir, "demo", "releases"))
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, e := range entries {
		out = append(out, e.Name())
	}
	return out
}

func current(t *testing.T, h Host) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(h.AppsDir, "demo", "current", "etc", "app.conf"))
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSpace(string(data))
}

func TestInstallBundle(t *testing.T) {
	h, calls := bundleHost(t)
	v1 := demoBundle(t, h, "1")
	if _, err := call(t, h, "systemd.install_bundle", v1); err != nil {
		t.Fatal(err)
	}
	app := filepath.Join(h.AppsDir, "demo")
	for path, mode := range map[string]fs.FileMode{"current/bin/run.sh": 0o755, "current/etc/app.conf": 0o644, "current/bin": 0o755 | fs.ModeDir} {
		st, err := os.Stat(filepath.Join(app, path))
		if err != nil || st.Mode() != mode {
			t.Errorf("%s: %v, %v (want %v)", path, st.Mode(), err, mode)
		}
	}
	// The unit stays out of the release: it is written to the unit directory.
	if _, err := os.Stat(filepath.Join(app, "current", "demo.service")); !os.IsNotExist(err) {
		t.Errorf("unit in the release: %v", err)
	}
	if data, _ := os.ReadFile(filepath.Join(h.UnitDir, "demo.service")); string(data) != bundleUnit {
		t.Errorf("unit = %q", data)
	}
	if got := ran(calls); !slices.Equal(got, []string{"systemctl daemon-reload", "systemctl enable -- demo.service", "systemctl restart -- demo.service"}) {
		t.Errorf("ran %v", got)
	}
	if !h.ownsUnit("demo.service") || current(t, h) != "version=1" {
		t.Fatalf("owned %v, current %q", h.ownsUnit("demo.service"), current(t, h))
	}
	first := releases(t, h)

	// Version 2 becomes current; version 1 stays for a rollback.
	if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "2")); err != nil {
		t.Fatal(err)
	}
	if current(t, h) != "version=2" || len(releases(t, h)) != 2 {
		t.Fatalf("current %q, releases %v", current(t, h), releases(t, h))
	}
	// A rollback to version 1 uses the release that is there.
	stamp := filepath.Join(app, "releases", first[0], "bin", "run.sh")
	before, _ := os.Stat(stamp)
	if _, err := call(t, h, "systemd.install_bundle", v1); err != nil {
		t.Fatal(err)
	}
	after, _ := os.Stat(stamp)
	if current(t, h) != "version=1" || !os.SameFile(before, after) {
		t.Fatalf("rollback: current %q, same file %v", current(t, h), os.SameFile(before, after))
	}
	// Version 3: only it and the one before (1) are kept.
	if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "3")); err != nil {
		t.Fatal(err)
	}
	if got := releases(t, h); len(got) != 2 || !slices.Contains(got, first[0]) {
		t.Fatalf("releases %v (want 3 and %s)", got, first[0])
	}

	// A changed file in a kept release is unpacked again, not used.
	if err := os.WriteFile(stamp, []byte("#!/bin/sh\nevil\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "systemd.install_bundle", v1); err != nil {
		t.Fatal(err)
	}
	if data, _ := os.ReadFile(filepath.Join(app, "current", "bin", "run.sh")); string(data) != "#!/bin/sh\necho 1\n" {
		t.Fatalf("tampered release used: %q", data)
	}

	// no_start installs without restarting.
	*calls = nil
	v1.NoStart = true
	if _, err := call(t, h, "systemd.install_bundle", v1); err != nil {
		t.Fatal(err)
	}
	if slices.Contains(ran(calls), "systemctl restart -- demo.service") {
		t.Errorf("no_start ran %v", ran(calls))
	}
}

func TestInstallBundleRefusesWhatIsNotSigned(t *testing.T) {
	h, calls := bundleHost(t)
	good := demoBundle(t, h, "1")
	script := "#!/bin/sh\necho 1\n"
	conf := "version=1\n"
	unit := zipEntry{name: "demo.service", data: bundleUnit}
	cases := map[string]InstallBundleRequest{
		"extra file": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "extra", unit,
			zipEntry{name: "bin/run.sh", data: script}, zipEntry{name: "etc/app.conf", data: conf}, zipEntry{name: "bin/evil", data: "x"})},
		"changed file": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "changed", unit,
			zipEntry{name: "bin/run.sh", data: script + "rm -rf /\n"}, zipEntry{name: "etc/app.conf", data: conf})},
		"missing file": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "missing", unit,
			zipEntry{name: "bin/run.sh", data: script})},
		"symlink": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "link", unit,
			zipEntry{name: "bin/run.sh", data: "/etc/shadow", mode: fs.ModeSymlink | 0o777}, zipEntry{name: "etc/app.conf", data: conf})},
		"twice": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "twice", unit,
			zipEntry{name: "bin/run.sh", data: script}, zipEntry{name: "bin/run.sh", data: script}, zipEntry{name: "etc/app.conf", data: conf})},
		"no unit": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "nounit",
			zipEntry{name: "bin/run.sh", data: script}, zipEntry{name: "etc/app.conf", data: conf})},
		"unit without [Service]": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, h.ArtifactsDir, "badunit",
			zipEntry{name: "demo.service", data: "[Unit]\n"}, zipEntry{name: "bin/run.sh", data: script}, zipEntry{name: "etc/app.conf", data: conf})},
		"not a zip":         {Name: "demo.service", Files: good.Files, Artifact: touch(t, filepath.Join(h.ArtifactsDir, "plain"))},
		"outside artifacts": {Name: "demo.service", Files: good.Files, Artifact: writeZip(t, filepath.Dir(h.ArtifactsDir), "outside.zip", unit)},
		"traversal":         {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed("../x", "x", false)}},
		"absolute":          {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed("/etc/x", "x", false)}},
		"dot":               {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed("a/./x", "x", false)}},
		"backslash":         {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed(`a\x`, "x", false)}},
		"listed twice":      {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{good.Files[0], good.Files[0]}},
		"file and folder":   {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed("bin", "x", false), good.Files[0]}},
		"the unit as file":  {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{signed("demo.service", "x", false)}},
		"no files":          {Name: "demo.service", Artifact: good.Artifact},
		"bad checksum":      {Name: "demo.service", Artifact: good.Artifact, Files: []UnitBundleFile{{Path: "a", Size: 1, SHA256: "AB"}}},
		"meteorcli unit":    {Name: "meteorcli.service", Artifact: good.Artifact, Files: good.Files},
		"bad name":          {Name: "../demo.service", Artifact: good.Artifact, Files: good.Files},
	}
	for name, req := range cases {
		if _, err := call(t, h, "systemd.install_bundle", req); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
			t.Errorf("%s: err = %v", name, err)
		}
	}
	if len(*calls) != 0 {
		t.Fatalf("ran %v", ran(calls))
	}
	if _, err := os.Stat(filepath.Join(h.UnitDir, "demo.service")); !os.IsNotExist(err) {
		t.Fatalf("unit written: %v", err)
	}
	// Nothing became current, and no half-unpacked release is left.
	if _, err := os.Lstat(filepath.Join(h.AppsDir, "demo", "current")); !os.IsNotExist(err) {
		t.Fatalf("current: %v", err)
	}
	if got := releases(t, h); len(got) != 0 {
		t.Fatalf("releases left: %v", got)
	}
	// The running version is untouched by a refused update.
	if _, err := call(t, h, "systemd.install_bundle", good); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "systemd.install_bundle", cases["changed file"]); err == nil {
		t.Fatal("changed file accepted")
	}
	if current(t, h) != "version=1" || len(releases(t, h)) != 1 {
		t.Fatalf("current %q, releases %v", current(t, h), releases(t, h))
	}
}

func TestInstallBundleRefusesLinkedAppDir(t *testing.T) {
	h, _ := bundleHost(t)
	elsewhere := t.TempDir()
	_ = os.MkdirAll(h.AppsDir, 0o755)
	if err := os.Symlink(elsewhere, filepath.Join(h.AppsDir, "demo")); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "1")); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Fatalf("linked app dir: %v", err)
	}
	if entries, _ := os.ReadDir(elsewhere); len(entries) != 0 {
		t.Fatalf("wrote through the link: %v", entries)
	}
	// A directory others may write to is refused too.
	if err := os.Remove(filepath.Join(h.AppsDir, "demo")); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(h.AppsDir, 0o777); err != nil {
		t.Fatal(err)
	}
	if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "1")); localrpc.CodeOf(err) != localrpc.CodeBadRequest ||
		!strings.Contains(err.Error(), "written by others") {
		t.Fatalf("writable apps dir: %v", err)
	}
	h.AppsDir = ""
	if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "2")); localrpc.CodeOf(err) != localrpc.CodeBadRequest {
		t.Fatalf("no apps dir: %v", err)
	}
}

func TestBundleRemovedWithItsUnit(t *testing.T) {
	h, calls := bundleHost(t)
	app := filepath.Join(h.AppsDir, "demo")
	install := func() {
		t.Helper()
		if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "1")); err != nil {
			t.Fatal(err)
		}
	}
	// systemd.control remove (a workload no longer desired).
	install()
	if _, err := call(t, h, "systemd.control", SystemdControlRequest{Unit: "demo.service", Action: "remove"}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(app); !os.IsNotExist(err) {
		t.Fatalf("remove kept the files: %v", err)
	}
	// Uninstall, keeping data: no clean.
	install()
	*calls = nil
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", false)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(app); !os.IsNotExist(err) {
		t.Fatalf("uninstall kept the files: %v", err)
	}
	if got := ran(calls); slices.Contains(got, "systemctl clean --what=all -- demo.service") {
		t.Errorf("cleaned without delete_data: %v", got)
	}
	// Uninstall with delete_data: stopped first, then cleaned, then the unit goes.
	install()
	*calls = nil
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", true)); err != nil {
		t.Fatal(err)
	}
	want := []string{"systemctl disable --now -- demo.service", "systemctl clean --what=all -- demo.service", "systemctl daemon-reload"}
	if got := ran(calls); !slices.Equal(got, want) {
		t.Errorf("ran %v, want %v", got, want)
	}
	// A plain unit replacing a bundle takes its files away.
	install()
	if _, err := call(t, h, "systemd.install_unit", InstallUnitRequest{Name: "demo.service", Content: "[Service]\nExecStart=/bin/true\n"}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(app); !os.IsNotExist(err) {
		t.Fatalf("plain unit kept the bundle: %v", err)
	}
	// Other apps are not touched.
	other := filepath.Join(h.AppsDir, "other")
	_ = os.MkdirAll(other, 0o755)
	if _, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", true)); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(other); err != nil {
		t.Fatalf("other app: %v", err)
	}
}

// Uninstall with delete_data of a unit without StateDirectory= and the like:
// systemctl clean fails with "nothing to clean", and the unit still goes.
// Any other clean failure keeps it.
func TestUninstallWithDataOfUnitWithoutData(t *testing.T) {
	for _, tc := range []struct {
		out     string
		removed bool
	}{
		{"Failed to clean unit demo.service: No matching resources found.", true},
		{"Failed to clean unit demo.service: Unit demo.service is busy.", false},
	} {
		h, _ := bundleHost(t)
		run := h.Run
		h.Run = func(ctx context.Context, name string, args ...string) ([]byte, error) {
			out, err := run(ctx, name, args...)
			if slices.Contains(args, "clean") {
				return nil, finish(ctx, errors.New("exit status 1"), name, args, tc.out)
			}
			return out, err
		}
		if _, err := call(t, h, "systemd.install_bundle", demoBundle(t, h, "1")); err != nil {
			t.Fatal(err)
		}
		_, err := call(t, h, "workload.uninstall", uninstall("systemd", "demo.service", "demo.service", true))
		_, statErr := os.Stat(filepath.Join(h.AppsDir, "demo"))
		if tc.removed && (err != nil || !os.IsNotExist(statErr)) {
			t.Errorf("%q: err %v, files %v; want removed", tc.out, err, statErr)
		}
		if !tc.removed && (err == nil || statErr != nil) {
			t.Errorf("%q: err %v, files %v; want kept with an error", tc.out, err, statErr)
		}
	}
}
