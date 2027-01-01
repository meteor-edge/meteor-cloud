package actions

import (
	"context"
	"fmt"

	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/helper"
)

// freeSpace removes Docker's build cache, old system logs and every image no
// container uses, and says how much that freed. It holds the workloads lock:
// a deploy has an image before it has a container.
func freeSpace(ctx context.Context, e env, _ api.Action) (string, error) {
	release, err := e.d.Workloads.AcquireSoon(ctx)
	if err != nil {
		return "", err
	}
	defer release()
	var before, after helper.StorageDisk
	if err := e.helper.Call(ctx, "storage.disk", nil, &before); err != nil {
		return "", err
	}
	if err := e.helper.Call(ctx, "storage.clean", helper.StorageCleanRequest{Images: true}, nil); err != nil {
		return "", err
	}
	if err := e.helper.Call(ctx, "storage.disk", nil, &after); err != nil {
		return "", err
	}
	freed := max(int64(after.Free)-int64(before.Free), 0)
	return fmt.Sprintf("Freed %d MB.", freed/1e6), nil
}
