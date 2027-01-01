package deploy

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

// deploy installs demo:<n> as revision n and returns its report.
func (e *env) deploy(n int) report {
	e.t.Helper()
	release := fmt.Sprintf("%08d-1111-1111-1111-111111111111", n)
	e.desire(dockerItem(release, fmt.Sprint(n, ".0"), n, map[string]any{"image": fmt.Sprint("demo:", n),
		"health_check": map[string]any{"timeout_seconds": 6, "stable_seconds": 2}}))
	return e.cycle()["demo-app"]
}

// wantImages checks which versions of demo are still on the disk.
func (e *env) wantImages(versions ...int) {
	e.t.Helper()
	var have []int
	for n := 1; n < 10; n++ {
		if e.host.images[imageID(fmt.Sprint("demo:", n))] {
			have = append(have, n)
		}
	}
	if !slices.Equal(have, versions) {
		e.t.Errorf("images on the disk: %v, want %v", have, versions)
	}
}

func TestAnUpdateKeepsTheCurrentAndThePreviousImage(t *testing.T) {
	e := newEnv(t)
	for n, want := range [][]int{{1}, {1, 2}, {2, 3}, {3, 4}} {
		if got := e.deploy(n + 1); got.status() != statusInSync {
			t.Fatalf("report %v", got)
		}
		e.wantImages(want...)
	}
}

func TestARolledBackImageIsRemoved(t *testing.T) {
	e := newEnv(t)
	e.deploy(1)
	e.deploy(2)
	e.host.broken["demo:3"] = true
	if got := e.deploy(3); got.status() != statusRolledBack {
		t.Fatalf("report %v", got)
	}
	e.wantImages(1, 2)
}

func TestTheFirstUpdateOfAnOlderAgentsAppKeepsItsImage(t *testing.T) {
	e := newEnv(t)
	e.deploy(1)
	if err := e.d.State.Remove(imagesFile); err != nil {
		t.Fatal(err)
	}
	e.deploy(2)
	e.wantImages(1, 2)
	e.deploy(3)
	e.wantImages(2, 3)
}

func TestAnImageAnotherWorkloadKeepsStays(t *testing.T) {
	e := newEnv(t)
	e.deploy(1)
	e.m.images.change(func(all map[string]workloadImages) {
		all["other"] = workloadImages{Previous: []string{imageID("demo:1")}}
	})
	e.deploy(2)
	e.deploy(3)
	e.wantImages(1, 2, 3)
}

func TestUninstallRemovesTheImagesOfEveryVersion(t *testing.T) {
	e := newEnv(t)
	e.deploy(1)
	e.deploy(2)
	if _, err := e.uninstaller().Uninstall(context.Background(), "demo-app", 2, false); err != nil {
		t.Fatal(err)
	}
	e.wantImages()
	if all, err := e.m.images.load(); err != nil || len(all) != 0 {
		t.Errorf("still recorded: %v, %v", all, err)
	}
}

func TestANearlyFullDiskIsCleanedAndTakesNoNewVersion(t *testing.T) {
	e := newEnv(t)
	e.deploy(1)
	e.deploy(2)
	e.host.free = 100 << 20
	got := e.deploy(3)
	if got.status() != statusFailed || !strings.HasPrefix(got.lastError(), "Not enough disk space: 100 MB free, at least 819 MB") {
		t.Fatalf("report %v", got)
	}
	e.wantImages(2) // the running one
	if e.host.containers["demo-app"] != "demo:2" {
		t.Errorf("running %s", e.host.containers["demo-app"])
	}

	// A disk that stays full is not cleaned every cycle.
	e.cycle()
	if n := e.host.count("storage.clean"); n != 1 {
		t.Errorf("cleaned %d times", n)
	}
	e.m.cleanedAt = e.m.cleanedAt.Add(-cleanEvery - time.Minute)
	e.host.free = 0
	if got := e.cycle()["demo-app"]; got.status() != statusInSync {
		t.Errorf("with room again: %v", got)
	}
}

func TestMinFree(t *testing.T) {
	const gb = 1 << 30
	for total, want := range map[uint64]uint64{8 * gb: 500 << 20, 20 * gb: gb, 1000 * gb: 2 * gb} {
		if got := minFree(total); got != want {
			t.Errorf("minFree(%d GB) = %d MB, want %d MB", total/gb, got>>20, want>>20)
		}
	}
}
