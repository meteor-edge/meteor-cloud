package deploy

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"

	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/credstore"
	"meteorcloud/meteorcli/internal/helper"
	"meteorcloud/meteorcli/internal/state"
	wl "meteorcloud/meteorcli/internal/workload"
)

// uninstalledFile records the workloads workload_uninstall removed: the desired
// revision each uninstall ended. A desired item of that workload with this
// revision or an older one is ignored afterwards: it is from a list fetched
// before the uninstall, and installing it would bring the workload back. A new
// deploy has a newer revision and installs as usual.
const uninstalledFile = "uninstalled-software.json"

const uninstalledVersion = 1

type uninstalled struct{ store *state.Store }

func (u uninstalled) load() map[string]int {
	out := map[string]int{}
	var raw struct {
		Workloads map[string]int `json:"workloads"`
	}
	if _, err := u.store.Read(uninstalledFile, &raw); err == nil && raw.Workloads != nil {
		out = raw.Workloads
	}
	return out
}

// covers reports whether an uninstall ended revision (or a newer one) of key.
func (u uninstalled) covers(key string, revision int) bool {
	ended, ok := u.load()[key]
	return ok && revision <= ended
}

func (u uninstalled) record(key string, revision int) error {
	all := u.load()
	if revision <= all[key] {
		return nil
	}
	all[key] = revision
	if err := u.store.Write(uninstalledFile, uninstalledVersion, struct {
		Workloads map[string]int `json:"workloads"`
	}{all}); err != nil {
		return fmt.Errorf("uninstalled software: %w", err)
	}
	return nil
}

// Uninstaller removes workloads (the workload_uninstall action). Call it with
// the workloads lock held, so no deploy runs meanwhile.
type Uninstaller struct {
	State  *state.Store
	Paths  config.Paths
	Helper interface {
		Call(ctx context.Context, op string, params, out any) error
	}
}

// Uninstall removes the workload key: what the helper can prove MeteorCloud
// deployed (containers, unused images, the compose project and its directory,
// the unit; volumes when deleteData), then this device's records of it: the
// applied entry, a stop, its application token and its cached artifact. A
// workload this device does not have is done. revision is the desired revision
// the uninstall ended (0: unknown).
func (u Uninstaller) Uninstall(ctx context.Context, key string, revision int, deleteData bool) (helper.WorkloadUninstallReply, error) {
	var reply helper.WorkloadUninstallReply
	// First, so a list fetched before the uninstall cannot bring it back even
	// when the removal fails halfway.
	if revision > 0 {
		if err := (uninstalled{u.State}).record(key, revision); err != nil {
			return reply, err
		}
	}
	applied := appliedState{store: u.State}
	all, err := applied.load()
	if err != nil {
		return reply, err
	}
	rec, had := all[key]
	if had && revision > 0 && rec.Revision > revision {
		// A newer deploy of the workload was applied before this (older) order
		// reached the device: it is not the software the uninstall was for.
		reply.Kept = append(reply.Kept, fmt.Sprintf("revision %d of %s, deployed after the uninstall", rec.Revision, key))
		return reply, nil
	}
	if had && rec.Item != nil && nameKeys[rec.Item.kind()] != "" {
		in := installedFrom(rec.Item)
		req := helper.WorkloadUninstallRequest{DeleteData: deleteData,
			WorkloadRequest: helper.WorkloadRequest{Kind: in.Kind, Key: key, Name: in.Name}}
		if err := u.Helper.Call(ctx, "workload.uninstall", req, &reply); err != nil {
			return reply, err
		}
	}
	if had {
		delete(all, key)
		if err := applied.write(all); err != nil {
			return reply, err
		}
	}
	if err := (wl.Stops{Store: u.State}).Set(key, wl.Stop{}); err != nil {
		return reply, err
	}
	creds := credstore.Store{Root: u.Paths.AppCredentialsDir()}
	if err := os.RemoveAll(creds.Dir(key)); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return reply, err
	}
	if had && rec.Item != nil {
		u.dropArtifact(rec.Item.artifactID(), all)
	}
	return reply, nil
}

// dropArtifact deletes a cached download no other workload was installed from.
func (u Uninstaller) dropArtifact(id string, others map[string]workload) {
	if id == "" || filepath.Base(id) != id || id == "." || id == ".." {
		return
	}
	for _, w := range others {
		if w.Item != nil && w.Item.artifactID() == id {
			return
		}
	}
	path := filepath.Join(u.Paths.ArtifactsDir, id)
	_ = os.Remove(path)
	_ = os.Remove(path + ".sha256")
}
