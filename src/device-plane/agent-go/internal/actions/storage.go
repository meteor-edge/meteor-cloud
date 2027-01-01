package actions

import (
	"context"
	"fmt"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/helper"
)

// freeSpace removes old system logs, every image no container uses and
// Docker's build cache, and says how much that freed. It holds the workloads
// lock: a deploy has an image before it has a container.
func freeSpace(ctx context.Context, e env, _ api.Action) (string, error) {
	release, err := e.d.Workloads.AcquireSoon(ctx)
	if err != nil {
		return "", err
	}
	defer release()
	// Also after an error: a part of it may have worked.
	defer e.d.Signals.Publish(agent.StorageFreed{})
	var reply helper.StorageCleanReply
	if err := e.helper.Call(ctx, "storage.clean", helper.StorageCleanRequest{Images: true}, &reply); err != nil {
		return "", err
	}
	return fmt.Sprintf("Freed %d MB.", reply.Freed/1e6), nil
}
