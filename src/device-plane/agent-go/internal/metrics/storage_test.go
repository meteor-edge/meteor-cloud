package metrics

import (
	"context"
	"encoding/json"
	"errors"
	"testing"

	"meteorcloud/meteorcli/internal/agenttest"
	"meteorcloud/meteorcli/internal/fakecp"
)

// usages answers storage.usage with one map after the other, then fails.
type usages []map[string]int64

func (u *usages) Call(_ context.Context, _ string, _, out any) error {
	if len(*u) == 0 {
		return errors.New("too slow")
	}
	b, _ := json.Marshal((*u)[0])
	*u = (*u)[1:]
	return json.Unmarshal(b, out)
}

func TestStorageKeepsWhatItCannotMeasure(t *testing.T) {
	d := agenttest.Deps(t, fakecp.New(t), nil, nil)
	h := &usages{
		{"storage_images_bytes": 7, "storage_system_logs_bytes": 1},
		{"storage_system_logs_bytes": 2}, // Docker did not answer
	}
	s := &storage{}
	for i, want := range []struct {
		complete bool
		logs     int64
	}{{true, 1}, {false, 2}, {false, 2}} {
		complete := s.measure(context.Background(), d, h)
		got := s.get()
		if complete != want.complete || got["storage_images_bytes"] != 7 || got["storage_system_logs_bytes"] != want.logs {
			t.Errorf("measurement %d: %v, complete %v", i, got, complete)
		}
	}
}
