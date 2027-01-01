package helper

import (
	"context"
	"encoding/json"
	"io/fs"
	"path/filepath"
	"sync"
	"syscall"
	"time"

	"meteorcloud/meteorcli/internal/localrpc"
)

// What uses the disk, for the console's Storage card. This only reads.

// dockerDFTimeout bounds `docker system df`, which walks every volume.
const dockerDFTimeout = time.Minute

// dockerDF is held while Docker measures itself: older versions refuse a
// second measurement at the same time.
var dockerDF sync.Mutex

// diskUseMetrics maps Docker's own types to metric names.
var diskUseMetrics = map[string]string{
	"Images":        "storage_images_bytes",
	"Containers":    "storage_containers_bytes",
	"Local Volumes": "storage_volumes_bytes",
	"Build Cache":   "storage_build_cache_bytes",
}

// storageUsage answers with device metrics, name to bytes. What this device
// does not have, or could not be measured now, is left out.
func (h Host) storageUsage(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	if err := decode(raw, &struct{}{}); err != nil {
		return nil, err
	}
	_, docker := h.dockerInfo(ctx)
	usage := map[string]int64{}
	for name, dir := range map[string]string{
		"storage_system_logs_bytes":    "/var/log",
		"storage_container_logs_bytes": filepath.Join(docker, "containers"),
	} {
		if n, ok := dirSize(ctx, dir); ok {
			usage[name] = n
		}
	}
	// Docker's data on a disk of its own, such as an NVMe drive.
	if !sameDisk("/", docker) {
		if disk, err := diskOf(docker); err == nil {
			usage["docker_disk_used_bytes"] = int64(disk.Used)
			usage["docker_disk_total_bytes"] = int64(disk.Total)
		}
	}
	dctx, cancel := context.WithTimeout(ctx, dockerDFTimeout)
	defer cancel()
	items, err := h.dockerDiskUse(dctx)
	if err != nil {
		return usage, nil // no Docker, or too slow: the rest is still good
	}
	for _, i := range items {
		if name := diskUseMetrics[i.Type]; name != "" {
			usage[name] = i.Size
		}
	}
	return usage, nil
}

// dirSize adds up what the files below dir take on its disk, without what is
// mounted below it (a container's /dev/shm is memory). ok is false when there
// is no such directory or time ran out.
func dirSize(ctx context.Context, dir string) (total int64, ok bool) {
	err := filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if err != nil {
			if path == dir {
				return err
			}
			return nil // a file that just went away
		}
		if d.IsDir() && !sameDisk(dir, path) {
			return filepath.SkipDir
		}
		if info, err := d.Info(); err == nil {
			if st, ok := info.Sys().(*syscall.Stat_t); ok {
				total += int64(st.Blocks) * 512
			}
		}
		return nil
	})
	return total, err == nil
}

// sameDisk reports whether b is on the disk of a, or does not exist.
func sameDisk(a, b string) bool {
	var sa, sb syscall.Stat_t
	if syscall.Stat(a, &sa) != nil || syscall.Stat(b, &sb) != nil {
		return true
	}
	return sa.Dev == sb.Dev
}
