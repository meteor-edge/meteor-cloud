package osengine

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// kairos drives kairos-agent. Kairos has no commit step: a boot that comes up
// is kept, and its boot assessment falls back to the passive image when a boot
// fails. A manual rollback (bootentry --select fallback) lasts one boot, so
// the agent re-installs the previous image to make it stick
// (Caps.PersistentRollback false). Docs: https://kairos.io/docs/upgrade/manual/,
// https://kairos.io/docs/upgrade/boot_assessment/
type kairos struct{ env Env }

func (k *kairos) Name() string { return Kairos }

func (k *kairos) Caps() Caps {
	return Caps{ExplicitCommit: false, PersistentRollback: false, Sources: []string{SourceOCI}}
}

// ociRefRe is the only image Install takes: a repository on a named registry, by digest.
var ociRefRe = regexp.MustCompile(`^([a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?)/[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}$`)

// ValidOCIRef reports whether ref is registry/repository@sha256:digest.
func ValidOCIRef(ref string) bool { return len(ref) <= 512 && ociRefRe.MatchString(ref) }

func (k *kairos) State(ctx context.Context) (State, error) {
	st := State{Engine: Kairos, Caps: k.Caps(), Booted: k.env.Image.ArtifactName, DeviceType: k.env.Image.Board}
	if v, err := k.env.Run(ctx, nil, "kairos-agent", "version"); err == nil {
		st.EngineVersion = firstLine(string(v))
	}
	st.ActiveSlot = k.bootEntry()
	if ref, err := os.ReadFile(filepath.Join(k.env.Root, kairosStagedFile)); err == nil {
		st.Staged = strings.TrimSpace(string(ref))
	}
	return st, nil
}

// kairosStagedFile names the image the last upgrade wrote in this boot. It is
// root-only on /run, so a reboot clears it: Kairos has no pending flag, and without it a
// completed install whose record could not be saved would be installed again.
const kairosStagedFile = "/run/meteorcli-helper/os-staged"

// bootEntry says which image booted, from the kernel command line
// (cos-img/filename=/cOS/active.img, passive.img, or a recovery boot).
func (k *kairos) bootEntry() string {
	data, err := os.ReadFile(filepath.Join(k.env.Root, "/proc/cmdline"))
	if err != nil {
		return ""
	}
	line := string(data)
	switch {
	case strings.Contains(line, "passive.img"):
		return "passive"
	case strings.Contains(line, "recovery"):
		return "recovery"
	case strings.Contains(line, "active.img"):
		return "active"
	}
	return ""
}

func (k *kairos) Install(ctx context.Context, src Source) error {
	if src.Kind() != SourceOCI || !ValidOCIRef(src.OCIRef) {
		return errors.New("kairos installs from an OCI image pinned by digest (registry/repo@sha256:...)")
	}
	var env []string
	if src.Username != "" || src.Password != "" {
		dir, err := k.dockerConfig(src)
		if err != nil {
			return err
		}
		defer os.RemoveAll(dir)
		env = []string{"DOCKER_CONFIG=" + dir}
	}
	staged := filepath.Join(k.env.Root, kairosStagedFile)
	_ = os.Remove(staged)
	if _, err := k.env.Run(ctx, env, "kairos-agent", "upgrade", "--source", "oci:"+src.OCIRef); err != nil {
		return fmt.Errorf("kairos-agent upgrade: %w", err)
	}
	if err := os.MkdirAll(filepath.Dir(staged), 0o700); err == nil {
		_ = os.WriteFile(staged, []byte(src.OCIRef+"\n"), 0o600)
	}
	return nil
}

// dockerConfig writes a private Docker config with the pull credential for
// the image's registry; kairos-agent reads $DOCKER_CONFIG/config.json.
func (k *kairos) dockerConfig(src Source) (string, error) {
	registry := ociRefRe.FindStringSubmatch(src.OCIRef)[1]
	dir, err := os.MkdirTemp(k.env.TempDir, "meteorcli-os-auth-")
	if err != nil {
		return "", fmt.Errorf("registry credentials: %w", err)
	}
	auth := base64.StdEncoding.EncodeToString([]byte(src.Username + ":" + src.Password))
	data, _ := json.Marshal(map[string]any{"auths": map[string]any{registry: map[string]string{"auth": auth}}})
	if err := os.WriteFile(filepath.Join(dir, "config.json"), data, 0o600); err != nil {
		os.RemoveAll(dir)
		return "", fmt.Errorf("registry credentials: %w", err)
	}
	return dir, nil
}

func (k *kairos) Commit(context.Context) error { return ErrAutoCommit }

func (k *kairos) Rollback(ctx context.Context) error {
	if _, err := k.env.Run(ctx, nil, "kairos-agent", "bootentry", "--select", "fallback"); err != nil {
		return fmt.Errorf("kairos-agent bootentry: %w", err)
	}
	return nil
}
