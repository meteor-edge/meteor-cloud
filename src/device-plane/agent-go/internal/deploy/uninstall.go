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
	"meteorcloud/meteorcli/internal/deploy/runtime"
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

// load reads the file. Only a missing or damaged one (moved aside by the store)
// is empty: any other error is returned, so a workload is not reinstalled, nor
// the other workloads' records dropped, because the file could not be read.
func (u uninstalled) load() (map[string]int, error) {
	var raw struct {
		Workloads map[string]int `json:"workloads"`
	}
	_, err := u.store.Read(uninstalledFile, &raw)
	switch {
	case errors.Is(err, fs.ErrNotExist), errors.Is(err, state.ErrCorrupt):
		return map[string]int{}, nil
	case err != nil:
		return nil, fmt.Errorf("uninstalled software: %w", err)
	}
	if raw.Workloads == nil {
		return map[string]int{}, nil
	}
	return raw.Workloads, nil
}

// covers reports whether an uninstall ended revision (or a newer one) of key.
func (u uninstalled) covers(key string, revision int) (bool, error) {
	all, err := u.load()
	if err != nil {
		return false, err
	}
	ended, ok := all[key]
	return ok && revision <= ended, nil
}

// revision is the newest revision an uninstall of key ended (0 for none).
func (u uninstalled) revision(key string) (int, error) {
	all, err := u.load()
	if err != nil {
		return 0, err
	}
	return all[key], nil
}

func (u uninstalled) record(key string, revision int) error {
	all, err := u.load()
	if err != nil {
		return err
	}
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
	Helper runtime.Caller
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
	images{store: u.State, helper: u.Helper}.forget(ctx, key)
	if had {
		if all, err = applied.remove(key); err != nil {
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
