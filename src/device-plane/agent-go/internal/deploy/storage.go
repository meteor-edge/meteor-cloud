package deploy

import (
	"context"
	"fmt"
	"time"

	"meteorcloud/meteorcli/internal/helper"
)

// A nearly full disk breaks apps and the agent in ways that are hard to fix
// from afar. Below minFree the agent removes what nobody needs, and installs
// nothing new until there is room again. It never removes an app's data.

// cleanEvery is how soon a disk that stays full is cleaned again.
const cleanEvery = 30 * time.Minute

// cleanTimeout is a little more than the helper allows a cleanup.
const cleanTimeout = 6 * time.Minute

// minFree is the space that must stay free: 5% of the disk, at least 500 MB
// and at most 2 GB.
func minFree(total uint64) uint64 {
	const mb = 1 << 20
	return min(max(total/20, 500*mb), 2048*mb)
}

// diskSpace returns the free space and whether it is too little. A disk that
// cannot be measured is not full: that must not stop a deploy.
func (m *Module) diskSpace(ctx context.Context) (disk helper.StorageDisk, low bool) {
	if err := m.helper.Call(ctx, "storage.disk", nil, &disk); err != nil {
		m.d.Log.Debug("could not measure the free disk space", "err", err)
		return disk, false
	}
	return disk, disk.Free < minFree(disk.Total)
}

// keepRoom cleans up when the disk is nearly full, at most every cleanEvery.
func (m *Module) keepRoom(ctx context.Context) {
	if !m.cleanedAt.IsZero() && m.clock.Now().Sub(m.cleanedAt) < cleanEvery {
		return
	}
	if _, low := m.diskSpace(ctx); !low {
		return
	}
	release, err := m.d.Workloads.Acquire(ctx)
	if err != nil {
		return // stopping
	}
	defer release()
	m.cleanUp(ctx)
}

// noRoom returns why a new version cannot be installed now, "" when it can.
func (m *Module) noRoom(ctx context.Context) string {
	disk, low := m.diskSpace(ctx)
	if !low {
		return ""
	}
	return fmt.Sprintf("Not enough disk space: %d MB free, at least %d MB must stay free. Remove an app or files you do not need.",
		disk.Free>>20, minFree(disk.Total)>>20)
}

// cleanUp frees space step by step and stops when there is enough. The images
// kept for a rollback go last: without them a rollback downloads again.
func (m *Module) cleanUp(ctx context.Context) {
	m.cleanedAt = m.clock.Now()
	before, _ := m.diskSpace(ctx)
	cctx, cancel := context.WithTimeout(ctx, cleanTimeout)
	defer cancel()
	if err := m.helper.Call(cctx, "storage.clean", nil, nil); err != nil {
		m.d.Log.Warn("could not remove the build cache and old logs", "err", err)
	}
	after, low := m.diskSpace(ctx)
	if low {
		m.images.removeOld(ctx, true)
		after, _ = m.diskSpace(ctx)
	}
	m.d.Log.Warn("the disk was nearly full; cleaned up", "free_mb_before", before.Free>>20, "free_mb_after", after.Free>>20)
}
