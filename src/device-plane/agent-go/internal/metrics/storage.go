package metrics

import (
	"context"
	"maps"
	"sync"
	"time"

	"meteorcloud/meteorcli/internal/agent"
)

const (
	storageEvery = 30 * time.Minute // measuring reads many files
	// storageRetry is for a measurement without Docker's answer, such as
	// before Docker is up after a boot.
	storageRetry   = 5 * time.Minute
	storageTimeout = 2 * time.Minute
)

// storage keeps the storage_* metrics. It measures on its own, so a slow disk
// does not hold up the other readings.
type storage struct {
	mu    sync.Mutex
	usage map[string]int64
}

func (s *storage) get() map[string]int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	return maps.Clone(s.usage)
}

// run measures now, then every half hour and after a user's cleanup.
func (s *storage) run(ctx context.Context, d agent.Deps, h caller) {
	freed := d.Signals.Subscribe(agent.Is(agent.StorageFreed{}))
	defer freed.Close()
	for {
		wait := storageRetry
		if s.measure(ctx, d, h) {
			wait = storageEvery
		}
		select {
		case <-ctx.Done():
			return
		case <-freed.C():
			freed.Take()
		case <-time.After(wait):
		}
	}
}

// measure keeps the last value of what could not be measured now. complete is
// false when Docker did not answer.
func (s *storage) measure(ctx context.Context, d agent.Deps, h caller) (complete bool) {
	ctx, cancel := context.WithTimeout(ctx, storageTimeout)
	defer cancel()
	var usage map[string]int64
	if err := h.Call(ctx, "storage.usage", nil, &usage); err != nil {
		d.Log.Debug("could not measure what uses the disk", "err", err)
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.usage == nil {
		s.usage = map[string]int64{}
	}
	maps.Copy(s.usage, usage)
	_, complete = usage["storage_images_bytes"]
	return complete
}
