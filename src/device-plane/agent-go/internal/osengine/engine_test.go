package osengine

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
)

// fakeRun records commands and answers from a table keyed by "name arg...".
type fakeRun struct {
	calls  [][]string
	envs   [][]string
	answer map[string]string
	fail   map[string]bool
	// seen is called with each command, for checks while it runs.
	seen func(env []string, name string, args []string)
}

func (f *fakeRun) run(_ context.Context, env []string, name string, args ...string) ([]byte, error) {
	cmd := append([]string{name}, args...)
	f.calls = append(f.calls, cmd)
	f.envs = append(f.envs, env)
	if f.seen != nil {
		f.seen(env, name, args)
	}
	key := strings.Join(cmd, " ")
	if f.fail[key] || f.fail[name] {
		return nil, errors.New(key + " failed")
	}
	return []byte(f.answer[key]), nil
}

func writeFile(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestLoadImage(t *testing.T) {
	root := t.TempDir()
	if _, err := LoadImage(root); !errors.Is(err, ErrNoImage) {
		t.Fatalf("missing file: %v", err)
	}
	writeFile(t, filepath.Join(root, ImageFile), `{"engine":"mender","artifact_name":"meteor-pios-2026.12.0","version":"2026.12.0","board":"raspberrypi4_64"}`)
	img, err := LoadImage(root)
	if err != nil || img.Engine != Mender || img.ArtifactName != "meteor-pios-2026.12.0" || img.Board != "raspberrypi4_64" {
		t.Fatalf("LoadImage = %+v, %v", img, err)
	}
	for _, bad := range []string{`{"engine":"Bad Engine"}`, `{"engine":"mender","artifact_name":"-x"}`, `not json`} {
		writeFile(t, filepath.Join(root, ImageFile), bad)
		if _, err := LoadImage(root); err == nil {
			t.Errorf("LoadImage accepted %s", bad)
		}
	}
}

func TestLoadImageReadsAStockKairos(t *testing.T) {
	root := t.TempDir()
	writeFile(t, filepath.Join(root, "/etc/os-release"), "ID=debian\nVERSION_ID=12\n")
	if _, err := LoadImage(root); !errors.Is(err, ErrNoImage) {
		t.Fatalf("plain Debian: %v", err)
	}
	writeFile(t, filepath.Join(root, "/etc/kairos-release"), `KAIROS_ID="kairos"
KAIROS_VERSION="v3.2.1"
KAIROS_FLAVOR="debian"
KAIROS_MODEL="rpi4"
KAIROS_TARGETARCH="arm64"
KAIROS_ARTIFACT="kairos-debian-bookworm-core-arm64-rpi4-v3.2.1"
`)
	img, err := LoadImage(root)
	want := Image{Engine: Kairos, ArtifactName: "kairos-debian-bookworm-core-arm64-rpi4-v3.2.1", Version: "3.2.1", Board: "raspberrypi4_64"}
	if err != nil || img != want {
		t.Fatalf("LoadImage = %+v, %v; want %+v", img, err, want)
	}

	// An older Kairos: the keys are in os-release, and no artifact key.
	old := t.TempDir()
	writeFile(t, filepath.Join(old, "/etc/os-release"), "NAME=\"kairos-core-ubuntu\"\nKAIROS_FLAVOR=ubuntu\nKAIROS_VERSION=v2.4.3\nKAIROS_MODEL=generic\nKAIROS_TARGETARCH=amd64\n")
	img, err = LoadImage(old)
	want = Image{Engine: Kairos, ArtifactName: "kairos-ubuntu-v2.4.3", Version: "2.4.3", Board: "amd64"}
	if err != nil || img != want {
		t.Fatalf("old Kairos: LoadImage = %+v, %v; want %+v", img, err, want)
	}

	// A stock Kairos hadron on a Pi 4 (kairos-release as shipped: no artifact key).
	hadron := t.TempDir()
	writeFile(t, filepath.Join(hadron, "/etc/kairos-release"), `KAIROS_ARCH="arm64"
KAIROS_FAMILY="hadron"
KAIROS_FLAVOR="hadron"
KAIROS_FLAVOR_RELEASE="v0.6.3"
KAIROS_ID="kairos"
KAIROS_MODEL="rpi4"
KAIROS_NAME="kairos-standard-hadron-v0.6.3"
KAIROS_RELEASE="v4.8.0"
KAIROS_TARGETARCH="arm64"
KAIROS_VARIANT="standard"
KAIROS_VERSION="v4.8.0"
`)
	img, err = LoadImage(hadron)
	want = Image{Engine: Kairos, ArtifactName: "kairos-hadron-v4.8.0", Version: "4.8.0", Board: "raspberrypi4_64"}
	if err != nil || img != want {
		t.Fatalf("hadron: LoadImage = %+v, %v; want %+v", img, err, want)
	}

	// os-image.json, when there, wins: our Kairos builds write it.
	writeFile(t, filepath.Join(root, ImageFile), `{"engine":"kairos","artifact_name":"meteor-os-2.0","board":"raspberrypi4_64"}`)
	if img, err := LoadImage(root); err != nil || img.ArtifactName != "meteor-os-2.0" {
		t.Fatalf("with os-image.json: %+v, %v", img, err)
	}
}

func TestNewAndNames(t *testing.T) {
	if !slices.Equal(Names(), []string{Kairos, Mender}) {
		t.Errorf("Names = %v", Names())
	}
	if _, err := New(Env{Image: Image{Engine: "rauc"}}); err == nil {
		t.Error("unknown engine accepted")
	}
	if !Known(Mender) || Known("rauc") {
		t.Error("Known is wrong")
	}
}

func TestMenderState(t *testing.T) {
	root := t.TempDir()
	writeFile(t, filepath.Join(root, "/data/mender/device_type"), "device_type=raspberrypi4_64\n")
	f := &fakeRun{answer: map[string]string{
		"mender-update show-artifact":                    "meteor-pios-2026.12.0\n",
		"mender-update --version":                        "5.0.1\nruntime: c++\n",
		"fw_printenv upgrade_available mender_boot_part": "upgrade_available=1\nmender_boot_part=3\n",
	}}
	eng, _ := New(Env{Root: root, Run: f.run, Image: Image{Engine: Mender}})
	st, err := eng.State(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	want := State{Engine: Mender, EngineVersion: "5.0.1", DeviceType: "raspberrypi4_64", Booted: "meteor-pios-2026.12.0",
		ActiveSlot: "3", Pending: true, Caps: Caps{ExplicitCommit: true, PersistentRollback: true, Sources: []string{SourceFile}}}
	if !stateEqual(st, want) {
		t.Errorf("State = %+v, want %+v", st, want)
	}
}

func TestMenderStateTrialBootReadsTheRunningSlot(t *testing.T) {
	// The Pi 4 lab: the new OS runs uncommitted from slot 3, and Mender still
	// names the previous OS until commit.
	f := &fakeRun{answer: map[string]string{
		"mender-update show-artifact":                    "meteor-pios-trixie-0.5.7-pi4\n",
		"fw_printenv upgrade_available mender_boot_part": "upgrade_available=1\nmender_boot_part=3\n",
	}}
	image := Image{Engine: Mender, ArtifactName: "meteor-pios-trixie-second"}
	eng, _ := New(Env{Root: t.TempDir(), Run: f.run, Image: image})
	st, err := eng.State(context.Background())
	if err != nil || st.Booted != "meteor-pios-trixie-second" || !st.Pending {
		t.Errorf("trial boot State = %+v, %v; want the running slot's os-image.json name", st, err)
	}
	// Committed (or rolled back by U-Boot): Mender's name is the truth.
	f.answer["fw_printenv upgrade_available mender_boot_part"] = "upgrade_available=0\nmender_boot_part=2\n"
	st, err = eng.State(context.Background())
	if err != nil || st.Booted != "meteor-pios-trixie-0.5.7-pi4" || st.Pending {
		t.Errorf("committed State = %+v, %v; want show-artifact's name", st, err)
	}
}

func TestMenderStateFallbacks(t *testing.T) {
	// No U-Boot tools (x86 with GRUB), no device_type file, unknown artifact.
	f := &fakeRun{
		answer: map[string]string{
			"mender-update show-artifact":                                  "unknown",
			"grub-mender-grubenv-print upgrade_available mender_boot_part": "upgrade_available=0\nmender_boot_part=2\n",
		},
		fail: map[string]bool{"fw_printenv": true},
	}
	eng, _ := New(Env{Root: t.TempDir(), Run: f.run, Image: Image{Engine: Mender, ArtifactName: "from-image", Board: "qemux86_64"}})
	st, err := eng.State(context.Background())
	if err != nil || st.Booted != "from-image" || st.DeviceType != "qemux86_64" || st.Pending || st.ActiveSlot != "2" {
		t.Errorf("State = %+v, %v", st, err)
	}
	f.fail["mender-update show-artifact"] = true
	if _, err := eng.State(context.Background()); err == nil {
		t.Error("State without mender-update should fail")
	}
}

func TestMenderStateNeedsTheBootEnvironment(t *testing.T) {
	// Neither tool answers: a trial boot cannot be told from a committed one.
	f := &fakeRun{answer: map[string]string{"mender-update show-artifact": "os-2"},
		fail: map[string]bool{"fw_printenv": true, "grub-mender-grubenv-print": true}}
	eng, _ := New(Env{Root: t.TempDir(), Run: f.run, Image: Image{Engine: Mender}})
	if st, err := eng.State(context.Background()); err == nil {
		t.Errorf("State without upgrade_available = %+v, want an error", st)
	}
	f.fail = nil
	f.answer["fw_printenv upgrade_available mender_boot_part"] = "mender_boot_part=2\n"
	if _, err := eng.State(context.Background()); err == nil {
		t.Error("State with only mender_boot_part should fail")
	}
	// The GRUB answer is valid: it is used whole, not mixed with U-Boot's.
	f.answer["grub-mender-grubenv-print upgrade_available mender_boot_part"] = "upgrade_available=0\nmender_boot_part=a\n"
	st, err := eng.State(context.Background())
	if err != nil || st.Pending {
		t.Fatalf("State with a valid GRUB answer = %+v, %v", st, err)
	}
}

func TestMenderCommands(t *testing.T) {
	f := &fakeRun{}
	eng, _ := New(Env{Run: f.run, Image: Image{Engine: Mender}})
	ctx := context.Background()
	if err := eng.Install(ctx, Source{File: "/var/lib/meteorcli/artifacts/a1", SHA256: strings.Repeat("a", 64)}); err != nil {
		t.Fatal(err)
	}
	if err := eng.Commit(ctx); err != nil {
		t.Fatal(err)
	}
	if err := eng.Rollback(ctx); err != nil {
		t.Fatal(err)
	}
	want := [][]string{
		{"mender-update", "install", "/var/lib/meteorcli/artifacts/a1"},
		{"mender-update", "commit"},
		{"mender-update", "rollback"},
	}
	if !slices.EqualFunc(f.calls, want, slices.Equal) {
		t.Errorf("calls = %v", f.calls)
	}
	if err := eng.Install(ctx, Source{OCIRef: "r.example/os@sha256:" + strings.Repeat("b", 64)}); err == nil {
		t.Error("mender accepted an OCI source")
	}
}

func TestKairos(t *testing.T) {
	root := t.TempDir()
	writeFile(t, filepath.Join(root, "/proc/cmdline"), "BOOT_IMAGE=/cOS/vmlinuz cos-img/filename=/cOS/passive.img panic=5\n")
	ref := "registry.example:5000/acme/meteor-os@sha256:" + strings.Repeat("c", 64)
	var authFile string
	f := &fakeRun{answer: map[string]string{"kairos-agent version": "v4.7.0\n"}}
	f.seen = func(env []string, name string, args []string) {
		if name == "kairos-agent" && len(args) > 0 && args[0] == "upgrade" {
			for _, e := range env {
				if dir, ok := strings.CutPrefix(e, "DOCKER_CONFIG="); ok {
					data, err := os.ReadFile(filepath.Join(dir, "config.json"))
					if err != nil {
						t.Fatal(err)
					}
					authFile = string(data)
					if st, _ := os.Stat(filepath.Join(dir, "config.json")); st.Mode().Perm() != 0o600 {
						t.Errorf("credential file mode %v", st.Mode())
					}
				}
			}
		}
	}
	eng, _ := New(Env{Root: root, Run: f.run, TempDir: t.TempDir(), Image: Image{Engine: Kairos, ArtifactName: "meteor-kairos-1.0.0", Board: "rpi4"}})
	ctx := context.Background()
	st, err := eng.State(ctx)
	if err != nil || st.Booted != "meteor-kairos-1.0.0" || st.ActiveSlot != "passive" || st.EngineVersion != "v4.7.0" || st.Caps.ExplicitCommit || st.Caps.PersistentRollback {
		t.Errorf("State = %+v, %v", st, err)
	}
	if err := eng.Install(ctx, Source{OCIRef: ref, Username: "device", Password: "s3cret"}); err != nil {
		t.Fatal(err)
	}
	last := f.calls[len(f.calls)-1]
	if !slices.Equal(last, []string{"kairos-agent", "upgrade", "--source", "oci:" + ref}) {
		t.Errorf("upgrade ran %v", last)
	}
	if strings.Contains(strings.Join(last, " "), "s3cret") {
		t.Error("password on the command line")
	}
	var cfg struct {
		Auths map[string]struct{ Auth string } `json:"auths"`
	}
	if err := json.Unmarshal([]byte(authFile), &cfg); err != nil {
		t.Fatalf("credential file %q: %v", authFile, err)
	}
	if got := cfg.Auths["registry.example:5000"].Auth; got != base64.StdEncoding.EncodeToString([]byte("device:s3cret")) {
		t.Errorf("auth = %q", got)
	}
	if err := eng.Commit(ctx); !errors.Is(err, ErrAutoCommit) {
		t.Errorf("Commit = %v", err)
	}
	if err := eng.Rollback(ctx); err != nil {
		t.Fatal(err)
	}
	if last := f.calls[len(f.calls)-1]; !slices.Equal(last, []string{"kairos-agent", "bootentry", "--select", "fallback"}) {
		t.Errorf("rollback ran %v", last)
	}
	for _, bad := range []string{"acme/os:latest", "registry.example/os:1.0", "registry.example/os@sha256:short"} {
		if err := eng.Install(ctx, Source{OCIRef: bad}); err == nil {
			t.Errorf("Install accepted %q", bad)
		}
	}
}

func TestExecInstallChecksTheFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "a1")
	writeFile(t, path, "mender artifact bytes")
	sum := sha256.Sum256([]byte("mender artifact bytes"))
	good := hex.EncodeToString(sum[:])
	f := &fakeRun{answer: map[string]string{"mender-update show-artifact": "next",
		"fw_printenv upgrade_available mender_boot_part": "upgrade_available=1\nmender_boot_part=3\n"}}
	env := Env{Root: t.TempDir(), Run: f.run, Image: Image{Engine: Mender}}
	ctx := context.Background()

	if r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{File: path, SHA256: strings.Repeat("0", 64)}}); r.OK || !strings.Contains(r.Error, "checksum") {
		t.Errorf("wrong checksum: %+v", r)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{File: link, SHA256: good}}); r.OK || !strings.Contains(r.Error, "regular") {
		t.Errorf("symlink: %+v", r)
	}
	for _, c := range f.calls {
		if c[0] == "mender-update" && len(c) > 1 && c[1] == "install" {
			t.Fatalf("installed a refused file: %v", c)
		}
	}
	// The engine gets the file that was hashed (an open descriptor), locked
	// read-only: a file renamed into place after the check is not what it
	// reads, and the file can no longer be opened for writing.
	f.seen = func(_ []string, name string, args []string) {
		if name != "mender-update" || len(args) < 2 || args[0] != "install" {
			return
		}
		if !strings.HasPrefix(args[1], "/proc/") {
			t.Errorf("install got path %s, not the verified descriptor", args[1])
		}
		if st, err := os.Stat(path); err != nil || st.Mode().Perm() != 0o444 {
			t.Errorf("the image is not read-only: %v %v", st, err)
		}
		if os.Geteuid() != 0 {
			if _, err := os.OpenFile(path, os.O_WRONLY, 0); err == nil {
				t.Error("the locked image opens for writing")
			}
		}
		if err := os.WriteFile(path+".evil", []byte("other bytes"), 0o644); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(path+".evil", path); err != nil {
			t.Fatal(err)
		}
		if data, _ := os.ReadFile(path); string(data) != "other bytes" {
			t.Fatalf("the source was not replaced: %q", data)
		}
		if data, err := os.ReadFile(args[1]); err != nil || string(data) != "mender artifact bytes" {
			t.Errorf("descriptor reads %q, %v", data, err)
		}
	}
	r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{File: path, SHA256: good}})
	if !r.OK || r.State == nil || r.State.Booted != "next" {
		t.Errorf("good file: %+v", r)
	}
	// A FIFO is refused without blocking.
	fifo := filepath.Join(dir, "fifo")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	if r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{File: fifo, SHA256: good}}); r.OK || !strings.Contains(r.Error, "regular") {
		t.Errorf("fifo: %+v", r)
	}
	f.seen = nil
	// The install worked but the state cannot be read right after: still OK.
	writeFile(t, path, "mender artifact bytes")
	delete(f.answer, "fw_printenv upgrade_available mender_boot_part")
	if r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{File: path, SHA256: good}}); !r.OK || r.State != nil || r.StateError == "" {
		t.Errorf("install with an unreadable state: %+v", r)
	}
	if r := Exec(ctx, env, Request{Op: OpState}); r.OK || r.Error == "" {
		t.Errorf("state that cannot be read: %+v", r)
	}
	if r := Exec(ctx, env, Request{Op: OpInstall, Source: Source{OCIRef: "r.example/os@sha256:" + strings.Repeat("d", 64)}}); r.OK {
		t.Error("mender accepted an OCI source through Exec")
	}
	if r := Exec(ctx, env, Request{Op: "format"}); r.OK || r.Error == "" {
		t.Errorf("unknown op: %+v", r)
	}
}

func TestExecCommitAndRollback(t *testing.T) {
	f := &fakeRun{fail: map[string]bool{"mender-update commit": true},
		answer: map[string]string{"fw_printenv upgrade_available mender_boot_part": "upgrade_available=0\n"}}
	env := Env{Run: f.run, Image: Image{Engine: Mender, ArtifactName: "x"}}
	ctx := context.Background()
	if r := Exec(ctx, env, Request{Op: OpCommit}); r.OK || r.State == nil {
		t.Errorf("failed commit: %+v", r)
	}
	if r := Exec(ctx, env, Request{Op: OpRollback}); !r.OK {
		t.Errorf("rollback: %+v", r)
	}
	kenv := Env{Root: t.TempDir(), Run: (&fakeRun{}).run, Image: Image{Engine: Kairos, ArtifactName: "k"}}
	if r := Exec(ctx, kenv, Request{Op: OpCommit}); !r.OK || !r.AutoCommit {
		t.Errorf("kairos commit: %+v", r)
	}
	if r := Exec(ctx, Env{Image: Image{Engine: "rauc"}}, Request{Op: OpState}); r.OK {
		t.Error("unknown engine ran")
	}
}

func stateEqual(a, b State) bool {
	return a.Engine == b.Engine && a.EngineVersion == b.EngineVersion && a.DeviceType == b.DeviceType &&
		a.Booted == b.Booted && a.ActiveSlot == b.ActiveSlot && a.Pending == b.Pending &&
		a.Caps.ExplicitCommit == b.Caps.ExplicitCommit && a.Caps.PersistentRollback == b.Caps.PersistentRollback &&
		slices.Equal(a.Caps.Sources, b.Caps.Sources)
}

func TestLockVerifiedRefusesAnOpenWriter(t *testing.T) {
	path := filepath.Join(t.TempDir(), "os.mender")
	data := []byte("mender artifact bytes")
	if err := os.WriteFile(path, data, 0o644); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(data)
	want := hex.EncodeToString(sum[:])
	// A writer that opened the file before it was locked could still change it.
	w, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		t.Fatal(err)
	}
	if f, err := LockVerified(path, want); err == nil {
		f.Close()
		w.Close()
		t.Skip("this file system has no leases")
	} else if !strings.Contains(err.Error(), "open for writing") {
		t.Fatalf("open writer: %v", err)
	}
	w.Close()
	f, err := LockVerified(path, want)
	if err != nil {
		t.Fatalf("no writer: %v", err)
	}
	f.Close()
}
