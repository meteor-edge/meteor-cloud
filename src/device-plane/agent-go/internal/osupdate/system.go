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

// CheckPersistence returns an error naming the first path that does not live
// on persistent storage: on the root filesystem (the next swap replaces it),
// or on a filesystem a reboot empties (tmpfs, an overlay with a RAM upper
// layer). A different device number alone is not enough.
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
		if fs, volatile := volatileMount(root, p); volatile {
			return fmt.Errorf("%s is on %s, which a reboot empties, not on persistent storage", p, fs)
		}
	}
	return nil
}

// volatileFS are filesystem types whose contents do not survive a reboot.
var volatileFS = map[string]bool{"tmpfs": true, "ramfs": true, "devtmpfs": true, "overlay": true, "zram": true}

// volatileMount reports the type of the mount that holds path when a reboot
// empties it. It reads <root>/proc/self/mountinfo; the mount whose mount
// point is the longest prefix of path wins (the last one of equal length,
// which is on top). Unreadable mountinfo reports nothing.
func volatileMount(root, path string) (string, bool) {
	data, err := os.ReadFile(filepath.Join(root, "/proc/self/mountinfo"))
	if err != nil {
		return "", false
	}
	best, fsType := -1, ""
	for _, line := range strings.Split(string(data), "\n") {
		f := strings.Fields(line)
		sep := -1
		for i, v := range f {
			if v == "-" {
				sep = i
				break
			}
		}
		if len(f) < 5 || sep < 0 || sep+1 >= len(f) {
			continue
		}
		mp := unescapeMount(f[4])
		if !within(path, mp) || len(mp) < best {
			continue
		}
		best, fsType = len(mp), f[sep+1]
	}
	return fsType, volatileFS[fsType]
}

// within reports whether path is dir or below it.
func within(path, dir string) bool {
	if dir == "/" {
		return strings.HasPrefix(path, "/")
	}
	return path == dir || strings.HasPrefix(path, dir+"/")
}

// unescapeMount undoes mountinfo's octal escapes (\040 is a space).
func unescapeMount(s string) string {
	if !strings.Contains(s, "\\") {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			if n, err := strconv.ParseUint(s[i+1:i+4], 8, 8); err == nil {
				b.WriteByte(byte(n))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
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
