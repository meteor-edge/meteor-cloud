package deploy

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/deploy/runtime"
	"meteorcloud/meteorcli/internal/osupdate"
	"meteorcloud/meteorcli/internal/update"
)

// OS releases (kind os_image, workload "os") go to internal/osupdate, not to
// a runtime: the update spans a reboot. docs/fleet/os-updates.md.

// osSpaceReserve is kept free on the data partition after an OS image download.
const osSpaceReserve = 512 << 20

// statusPending holds an app item back while the OS is swapped.
const statusPending = "pending"

// waitingForOS is the report of app work held back during an OS update.
const waitingForOS = "Waiting for the OS update to finish."

// osManager builds the OS update state machine for this cycle.
func (c *cycle) osManager(accepted []item) *osupdate.Manager {
	d := c.r.d
	root := d.Paths.Root
	return &osupdate.Manager{Deps: osupdate.Deps{
		Helper: c.r.helper, Store: d.State, Log: d.Log.With("os", "update"),
		Download: func(ctx context.Context, id, sum string) error {
			return c.ensureOSImage(ctx, osupdate.WorkloadKey, id, sum)
		},
		RemoveArtifact: c.removeArtifact,
		PullCredential: func(ctx context.Context) (string, string, error) {
			t, err := d.API.RegistryPullToken(ctx, c.token, osupdate.WorkloadKey)
			if err != nil {
				return "", "", c.check(err)
			}
			return t.Username, t.Password, nil
		},
		Health: func(ctx context.Context) map[string]string { return c.appHealth(ctx, accepted) },
		Persistence: func() error {
			if root != "" {
				return nil // a test or development tree is never an A/B device
			}
			return osupdate.CheckPersistence("", osupdate.PersistentPaths(d.Paths))
		},
		AgentUpdatePending: func() bool { return update.CheckNoPending(d.State) != nil },
		BootID:             func() string { return osupdate.BootID(root) },
		Uptime:             func() float64 { return osupdate.Uptime(root) },
		Now:                c.r.clock.Now,
	}}
}

// handleOS advances the desired OS release and returns its report.
func (c *cycle) handleOS(ctx context.Context, it item, accepted []item) (report, bool) {
	release, revision, _ := it.identity()
	rec, had := c.applied[osupdate.WorkloadKey]
	var previous *osupdate.Spec
	if had && rec.Item != nil && rec.ReleaseID != release {
		s := osupdate.SpecFrom(map[string]any(rec.Item.spec()))
		previous = &s
	}
	res := c.osManager(accepted).Handle(ctx, osupdate.Target{
		ReleaseID: release, Version: it.version(), Revision: revision,
		ArtifactID: it.artifactID(), SHA256: it.artifactSHA256(),
		Spec: osupdate.SpecFrom(map[string]any(it.spec())), Previous: previous,
	})
	if c.refused {
		return nil, false
	}
	steady := res.Applied && had && c.alreadyApplied(it, rec)
	if res.Applied && !steady {
		if err := c.r.applied.save(record{key: osupdate.WorkloadKey, release: release, revision: revision, item: it}); err != nil {
			c.r.d.Log.Error("record the applied OS release", "err", err)
		}
	}
	if res.Reboot {
		c.reboot = true
	}
	return osReport(it, res), !steady
}

// osReport turns a state machine result into a software report.
func osReport(it item, res osupdate.Result) report {
	health := runtime.Unknown
	switch res.Status {
	case osupdate.StatusInSync:
		health = runtime.Healthy
	case osupdate.StatusFailed, osupdate.StatusRolledBack:
		health = runtime.Unhealthy
	}
	r := report{"workload_key": osupdate.WorkloadKey, "sync_status": res.Status, "progress_percent": res.Percent,
		"health": health, "last_error": nullable(res.Error)}
	if res.Phase.Active() {
		r["phase"] = string(res.Phase)
	}
	if res.Status == osupdate.StatusInSync {
		r["installed_release_id"], r["installed_version"] = it["release_id"], it["release_version"]
	}
	return r
}

// heldBack is the report of an app item while the OS is swapped: nothing for
// an installed one (its last report stands), pending for one not installed yet.
func (c *cycle) heldBack(it item) report {
	if rec, ok := c.applied[it.key()]; ok && c.alreadyApplied(it, rec) {
		return nil
	}
	return report{"workload_key": it.key(), "sync_status": statusPending, "progress_percent": 0,
		"health": runtime.Unknown, "last_error": waitingForOS}
}

// appHealth is each installed app workload's health, for the OS health gate.
func (c *cycle) appHealth(ctx context.Context, accepted []item) map[string]string {
	out := map[string]string{}
	for _, it := range accepted {
		if it.kind() == osupdate.Kind || !c.tools[it.kind()] {
			continue
		}
		if rec, ok := c.applied[it.key()]; !ok || !c.alreadyApplied(it, rec) {
			continue
		}
		out[it.key()] = c.check1(ctx, it).Status
	}
	return out
}

// ensureOSImage downloads an OS image, resuming a partial download, after
// checking the space for it. Errors retrying cannot fix wrap osupdate.ErrPermanent.
func (c *cycle) ensureOSImage(ctx context.Context, key, id, expected string) error {
	if !api.ValidArtifactID(id) {
		return fmt.Errorf("invalid artifact id %q: %w", id, osupdate.ErrPermanent)
	}
	expected = strings.ToLower(expected)
	dest := c.artifactPath(id)
	if cached(dest, expected) {
		return nil
	}
	dir := filepath.Dir(dest)
	if err := os.MkdirAll(dir, 0o750); err != nil {
		return err
	}
	partial := filepath.Join(dir, "."+id+".partial")
	f, err := os.OpenFile(partial, os.O_RDWR|os.O_CREATE, 0o640)
	if err != nil {
		return err
	}
	defer f.Close()
	need := func(remaining int64) error {
		statfs := c.r.d.Host.Statfs
		if statfs == nil {
			return nil
		}
		if _, _, avail, ok := statfs(dir); ok && avail < uint64(remaining)+osSpaceReserve {
			return fmt.Errorf("the OS image needs %d MiB more, but %d MiB are free on %s", (remaining+osSpaceReserve)>>20, avail>>20, dir)
		}
		return nil
	}
	bucket := -1
	onProgress := func(received, total int64) {
		if total <= 0 || c.refused {
			return
		}
		// The download is the first half of the OS update's progress.
		percent := int(min(99, received*100/total)) / 2
		if percent/5 != bucket {
			bucket = percent / 5
			c.progress(ctx, key, percent)
		}
	}
	sum, err := c.r.d.API.DownloadResume(ctx, c.token, id, f, need, onProgress)
	if c.refused {
		return errAuth
	}
	var apiErr *api.Error
	switch {
	case err != nil && errors.As(err, &apiErr) && (apiErr.Code == "checksum_mismatch" || apiErr.Code == api.ErrNoSpace || apiErr.Code == "artifact_not_found"):
		return fmt.Errorf("%w: %w", err, osupdate.ErrPermanent)
	case err != nil:
		return c.check(err)
	case expected != "" && sum != expected:
		_ = f.Truncate(0)
		return fmt.Errorf("artifact %s does not match the signed checksum: %w", id, osupdate.ErrPermanent)
	}
	if err := errors.Join(f.Sync(), f.Close()); err != nil {
		return err
	}
	if err := os.Rename(partial, dest); err != nil {
		return err
	}
	if err := os.WriteFile(dest+".sha256", []byte(sum+"\n"), 0o640); err != nil {
		return err
	}
	c.r.d.Log.Info("downloaded OS image", "artifact", id)
	return nil
}

// removeArtifact deletes a downloaded artifact and its checksum file.
func (c *cycle) removeArtifact(id string) {
	if !api.ValidArtifactID(id) {
		return
	}
	dest := c.artifactPath(id)
	for _, p := range []string{dest, dest + ".sha256", filepath.Join(filepath.Dir(dest), "."+id+".partial")} {
		if err := os.Remove(p); err != nil && !errors.Is(err, os.ErrNotExist) {
			c.r.d.Log.Warn("remove artifact", "path", p, "err", err)
		}
	}
}
