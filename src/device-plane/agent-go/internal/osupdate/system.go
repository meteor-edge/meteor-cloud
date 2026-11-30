package osupdate

import (
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"meteorcloud/meteorcli/internal/config"
)

// BootID reads the kernel's id of this boot ("" when unknown).
func BootID(root string) string {
	data, err := os.ReadFile(filepath.Join(root, "/proc/sys/kernel/random/boot_id"))
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(data))
}

// Uptime reads the seconds since boot (a clock NTP cannot move).
func Uptime(root string) float64 {
	data, err := os.ReadFile(filepath.Join(root, "/proc/uptime"))
	if err != nil {
		return 0
	}
	f, err := strconv.ParseFloat(strings.Fields(string(data) + " 0")[0], 64)
	if err != nil {
		return 0
	}
	return f
}

// PersistentPaths are what must live on storage an OS swap does not replace
// (docs/fleet/os-updates.md, "Persistence contract"): identity and state,
// the agent's config, and /usr/local (the agent binary).
func PersistentPaths(p config.Paths) []string {
	return []string{
		filepath.Dir(p.StateDir), // /var/lib/meteorcli
		filepath.Dir(p.ConfigFile),
		filepath.Join(p.Root, "/usr/local/bin"),
	}
}

// CheckPersistence returns an error naming the first path that is on the same
// filesystem as the root filesystem: after the next swap it would be gone.
func CheckPersistence(root string, paths []string) error {
	rootDev, err := devNum(filepath.Join(root, "/"))
	if err != nil {
		return fmt.Errorf("persistence check: %w", err)
	}
	for _, p := range paths {
		dev, err := devNum(p)
		if err != nil {
			return fmt.Errorf("persistence check: %w", err)
		}
		if dev == rootDev {
			return fmt.Errorf("%s is on the root filesystem, not on persistent storage", p)
		}
	}
	return nil
}

func devNum(path string) (uint64, error) {
	var st syscall.Stat_t
	if err := syscall.Stat(path, &st); err != nil {
		return 0, err
	}
	return uint64(st.Dev), nil //nolint:unconvert // Dev is uint32 on some platforms
}

// Root filesystem modes (capabilities.os.root_mode, docs/fleet/os-updates.md
// "Filesystem protection").
const (
	RootReadOnlyOverlay = "ro-overlay"
	RootReadOnly        = "ro"
	RootReadWrite       = "rw"
)

// RootMode reads how / is mounted from /proc/mounts: an overlay whose lower
// layer is read-only (overlayroot, Kairos), plainly read-only, or writable.
func RootMode(root string) string {
	data, err := os.ReadFile(filepath.Join(root, "/proc/mounts"))
	if err != nil {
		return ""
	}
	mode := ""
	for _, line := range strings.Split(string(data), "\n") {
		f := strings.Fields(line)
		if len(f) < 4 || f[1] != "/" {
			continue
		}
		opts := "," + f[3] + ","
		switch {
		case f[2] == "overlay":
			mode = RootReadOnlyOverlay
		case strings.Contains(opts, ",ro,"):
			mode = RootReadOnly
		default:
			mode = RootReadWrite
		}
		// The last mount on / is the one in effect.
	}
	return mode
}
