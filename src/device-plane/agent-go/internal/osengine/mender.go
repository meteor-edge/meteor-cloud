package osengine

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// mender drives the Mender client in standalone mode (mender-update, 4.x and
// later): no Mender server is ever contacted; the mender-updated daemon is
// masked in the image. Docs: https://docs.mender.io/artifact-creation/standalone-deployment
//
// U-Boot (or GRUB on x86) keeps a trial boot uncommitted: a reboot before
// `mender-update commit` returns to the previous root partition.
type mender struct{ env Env }

func (m *mender) Name() string { return Mender }

func (m *mender) Caps() Caps {
	return Caps{ExplicitCommit: true, PersistentRollback: true, Sources: []string{SourceFile}}
}

// menderDataDirs is where mender-convert keeps the client's data (device_type);
// /var/lib/mender is a link to /data/mender on converted images.
var menderDataDirs = []string{"/data/mender", "/var/lib/mender"}

func (m *mender) State(ctx context.Context) (State, error) {
	st := State{Engine: Mender, Caps: m.Caps()}
	out, err := m.env.Run(ctx, nil, "mender-update", "show-artifact")
	if err != nil {
		return st, fmt.Errorf("mender-update show-artifact: %w", err)
	}
	st.Booted = lastLine(string(out))
	if st.Booted == "" || st.Booted == "unknown" {
		st.Booted = m.env.Image.ArtifactName
	}
	if v, err := m.env.Run(ctx, nil, "mender-update", "--version"); err == nil {
		st.EngineVersion = firstLine(string(v))
	}
	st.DeviceType = m.deviceType()
	vars := m.bootEnv(ctx, "upgrade_available", "mender_boot_part")
	// Without upgrade_available a trial boot cannot be told from a committed
	// one: that is an error, never "nothing pending".
	switch vars["upgrade_available"] {
	case "1":
		st.Pending = true
	case "0":
	default:
		return st, errors.New("cannot read upgrade_available from the boot environment (fw_printenv, grub-mender-grubenv-print)")
	}
	st.ActiveSlot = vars["mender_boot_part"]
	if st.Pending && m.env.Image.ArtifactName != "" {
		// Mender writes an update's name to its database only at commit: in a
		// trial boot show-artifact (and show-provides) still name the previous
		// OS, which would read as a rollback. Each slot carries its own
		// os-image.json, written with the artifact name (build-mender-ab.sh), so
		// the running slot's file names what booted: the new OS in a trial boot,
		// the old one between install and reboot. After a failed boot U-Boot
		// clears upgrade_available, so a rollback is never Pending.
		st.Booted = m.env.Image.ArtifactName
	}
	return st, nil
}

// deviceType reads device_type=<name> from the client's data directory.
func (m *mender) deviceType() string {
	for _, dir := range menderDataDirs {
		data, err := os.ReadFile(filepath.Join(m.env.Root, dir, "device_type"))
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(data), "\n") {
			if v, ok := strings.CutPrefix(strings.TrimSpace(line), "device_type="); ok {
				return strings.TrimSpace(v)
			}
		}
	}
	return m.env.Image.Board
}

// bootEnv reads bootloader variables: U-Boot (fw_printenv) on boards, the
// GRUB environment (grub-mender-grubenv-print) on x86. The first tool whose
// answer has a valid upgrade_available (0 or 1) is used, whole: variables of
// two backends are never mixed. No valid answer gives an empty map (State
// then fails).
func (m *mender) bootEnv(ctx context.Context, names ...string) map[string]string {
	for _, tool := range []string{"fw_printenv", "grub-mender-grubenv-print"} {
		raw, err := m.env.Run(ctx, nil, tool, names...)
		if err != nil && len(raw) == 0 {
			continue
		}
		out := map[string]string{}
		for _, line := range strings.Split(string(raw), "\n") {
			if k, v, ok := strings.Cut(strings.TrimSpace(line), "="); ok {
				out[k] = strings.TrimSpace(v)
			}
		}
		if up := out["upgrade_available"]; up == "0" || up == "1" {
			return out
		}
	}
	return map[string]string{}
}

func (m *mender) Install(ctx context.Context, src Source) error {
	if src.Kind() != SourceFile || src.File == "" {
		return errors.New("mender installs from a local .mender file")
	}
	if _, err := m.env.Run(ctx, nil, "mender-update", "install", src.File); err != nil {
		return fmt.Errorf("mender-update install: %w", err)
	}
	return nil
}

func (m *mender) Commit(ctx context.Context) error {
	if _, err := m.env.Run(ctx, nil, "mender-update", "commit"); err != nil {
		return fmt.Errorf("mender-update commit: %w", err)
	}
	return nil
}

func (m *mender) Rollback(ctx context.Context) error {
	if _, err := m.env.Run(ctx, nil, "mender-update", "rollback"); err != nil {
		return fmt.Errorf("mender-update rollback: %w", err)
	}
	return nil
}

func firstLine(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.IndexByte(s, '\n'); i >= 0 {
		return strings.TrimSpace(s[:i])
	}
	return s
}

func lastLine(s string) string {
	s = strings.TrimSpace(s)
	if i := strings.LastIndexByte(s, '\n'); i >= 0 {
		return strings.TrimSpace(s[i+1:])
	}
	return s
}
