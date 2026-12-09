package helper

import (
	"context"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"meteorcloud/meteorcli/internal/localrpc"
)

// workload.uninstall removes one deployed workload for good (the workload_uninstall
// action). As workload.control, it touches only what it can prove MeteorCloud
// deployed (workload_manage.go): the labelled container, the compose project
// brought up from its directory under ComposeDir, or a unit install_unit wrote.
//
//   - docker: the containers, then each image they ran that no other container
//     uses; with DeleteData their anonymous and named volumes, unless another
//     container mounts them.
//   - docker_compose: `compose down --remove-orphans` (with DeleteData `-v`), the
//     images and volumes as for docker, then the project's directory. With no
//     container left, DeleteData finds the volumes by the project's label while
//     its directory is still there.
//   - systemd: stop, disable and delete the unit file and its bundle's files
//     (AppsDir/<unit>); with DeleteData also what `systemctl clean --what=all`
//     removes (StateDirectory= and the like), first.
//
// A workload that is already gone is not an error: nothing is left to remove.

// WorkloadUninstallRequest is the params of workload.uninstall.
type WorkloadUninstallRequest struct {
	WorkloadRequest
	// DeleteData also removes the workload's volumes.
	DeleteData bool `json:"delete_data,omitempty"`
}

// WorkloadUninstallReply says what was removed, and what was left and why
// (an image another container uses, a volume another container mounts).
type WorkloadUninstallReply struct {
	Containers int      `json:"containers"`
	Images     []string `json:"images"`
	Volumes    []string `json:"volumes"`
	Kept       []string `json:"kept"`
}

func auditWorkloadUninstall(raw json.RawMessage) []any {
	var r WorkloadUninstallRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"kind", r.Kind, "workload", r.Key, "name", r.Name, "delete_data", r.DeleteData}
}

func (h Host) workloadUninstall(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r WorkloadUninstallRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	if err := r.validate(); err != nil {
		return nil, err
	}
	reply := WorkloadUninstallReply{Images: []string{}, Volumes: []string{}, Kept: []string{}}
	if r.Kind == "systemd" {
		return reply, h.uninstallUnit(ctx, r.Name, r.DeleteData)
	}
	return h.uninstallContainers(ctx, r, reply)
}

// uninstallUnit removes a unit install_unit wrote. A unit file the helper did
// not write is refused; a unit that is gone already is done.
func (h Host) uninstallUnit(ctx context.Context, name string, deleteData bool) error {
	// Only "no such file" means absent: an unreadable unit may still be running.
	st, err := os.Lstat(filepath.Join(h.UnitDir, name))
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	present := err == nil && st.Mode().IsRegular()
	recorded := false
	if h.StateDir != "" {
		_, recErr := os.Lstat(filepath.Join(h.StateDir, unitsDir, name))
		if recErr != nil && !errors.Is(recErr, fs.ErrNotExist) {
			return recErr
		}
		recorded = recErr == nil
	}
	switch {
	case present && !recorded:
		return notManaged("unit " + name)
	case !present && !recorded:
		// A bundle whose unit never got written: its files are ours (AppsDir).
		return h.removeAppDir(name)
	}
	return h.removeUnit(ctx, name, deleteData)
}

func (h Host) uninstallContainers(ctx context.Context, r WorkloadUninstallRequest, reply WorkloadUninstallReply) (any, error) {
	ids, err := h.containerIDs(ctx, r.WorkloadRequest)
	if err != nil {
		return nil, err
	}
	if len(ids) > MaxContainers {
		return nil, badRequest("too many containers belong to %s", r.Key)
	}
	if r.Kind == "docker_compose" && len(ids) > 0 {
		// Compose acts on the project name: a project that also has containers
		// from another directory is not all ours.
		all, err := h.dockerLines(ctx, "ps", "-a", "-q", "--no-trunc", "--filter", "label="+labelComposeProject+"="+r.Name)
		if err != nil {
			return nil, err
		}
		for _, id := range all {
			if !slices.Contains(ids, id) {
				return nil, badRequest("compose project %s also has containers MeteorCloud did not deploy", r.Name)
			}
		}
	}
	images, volumes := set{}, set{}
	for _, c := range h.containers(ctx, ids) {
		images.add(c.ImageID)
		for _, m := range c.Mounts {
			if m.Type == "volume" {
				volumes.add(m.Name)
			}
		}
	}
	if r.Kind == "docker_compose" && r.DeleteData && len(ids) == 0 {
		// No container left to find them through (removed by an earlier attempt,
		// or by hand): the project's volumes still carry its label.
		found, err := h.projectVolumes(ctx, r.Name)
		if err != nil {
			return nil, err
		}
		for _, v := range found {
			volumes.add(v)
		}
	}
	reply.Containers = len(ids)
	if len(ids) > 0 {
		var args []string
		if r.Kind == "docker" {
			args = append([]string{"rm", "-f"}, ids...)
			if r.DeleteData {
				args = append([]string{"rm", "-f", "-v"}, ids...)
			}
		} else {
			args = []string{"compose", "-p", r.Name, "down", "--remove-orphans"}
			if r.DeleteData {
				args = append(args, "--volumes")
			}
		}
		if _, err := h.engineRun(ctx, args...); err != nil {
			return nil, err
		}
	}
	// Images and volumes go only when nothing else uses them: another
	// workload, or a container the customer runs by hand.
	for _, image := range images.sorted() {
		if why := h.inUse(ctx, "ancestor="+image, "another container uses it"); why != "" {
			reply.Kept = append(reply.Kept, "image "+shortID(image)+": "+why)
			continue
		}
		if out, err := h.engineRun(ctx, "image", "rm", "-f", image); err != nil {
			reply.Kept = append(reply.Kept, "image "+shortID(image)+": "+firstLine(string(out)+" "+err.Error()))
			continue
		}
		reply.Images = append(reply.Images, image)
	}
	if r.DeleteData {
		for _, volume := range volumes.sorted() {
			if why := h.inUse(ctx, "volume="+volume, "another container mounts it"); why != "" {
				reply.Kept = append(reply.Kept, "volume "+volume+": "+why)
				continue
			}
			if out, err := h.engineRun(ctx, "volume", "rm", volume); err != nil {
				// Compose's --volumes may have removed it already.
				if !strings.Contains(strings.ToLower(string(out)), "no such volume") {
					reply.Kept = append(reply.Kept, "volume "+volume+": "+firstLine(string(out)+" "+err.Error()))
				}
				continue
			}
			reply.Volumes = append(reply.Volumes, volume)
		}
	}
	if r.Kind == "docker_compose" {
		if err := h.removeProjectDir(r.Name); err != nil {
			return nil, err
		}
	}
	return reply, nil
}

// projectVolumes lists the volumes labelled with compose project name, only
// while the project's directory under ComposeDir is there: it shows MeteorCloud
// deployed a project of that name. None otherwise.
func (h Host) projectVolumes(ctx context.Context, name string) ([]string, error) {
	if h.ComposeDir == "" || name == "" || strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
		return nil, badRequest("%q is not a compose project name", name)
	}
	st, err := os.Lstat(filepath.Join(h.ComposeDir, name))
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return nil, nil
	case err != nil:
		return nil, err
	case !st.IsDir():
		return nil, nil
	}
	return h.dockerLines(ctx, "volume", "ls", "-q", "--filter", "label="+labelComposeProject+"="+name)
}

// inUse says why an image or volume must stay: a container matches filter, or
// the check failed (when in doubt, keep it).
func (h Host) inUse(ctx context.Context, filter, used string) string {
	users, err := h.dockerLines(ctx, "ps", "-a", "-q", "--filter", filter)
	switch {
	case err != nil:
		return "could not check what uses it: " + firstLine(err.Error())
	case len(users) > 0:
		return used
	}
	return ""
}

// removeProjectDir deletes ComposeDir/name: the compose file and the env files
// the deploy wrote. name was checked against projectRe.
func (h Host) removeProjectDir(name string) error {
	if h.ComposeDir == "" || name == "" || strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
		return badRequest("%q is not a compose project name", name)
	}
	dir := filepath.Join(h.ComposeDir, name)
	if filepath.Dir(dir) != filepath.Clean(h.ComposeDir) {
		return badRequest("%q is not a compose project name", name)
	}
	// RemoveAll deletes a symlink itself, never what it points to.
	if err := os.RemoveAll(dir); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

func shortID(id string) string {
	id = strings.TrimPrefix(id, "sha256:")
	if len(id) > 12 {
		return id[:12]
	}
	return id
}
