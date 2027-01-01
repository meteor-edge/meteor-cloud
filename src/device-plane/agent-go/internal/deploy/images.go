package deploy

import (
	"context"
	"errors"
	"io/fs"
	"log/slog"
	"slices"

	"meteorcloud/meteorcli/internal/deploy/runtime"
	"meteorcloud/meteorcli/internal/helper"
	"meteorcloud/meteorcli/internal/state"
)

// imagesFile records the Docker images of each workload, so that an update
// does not leave every older version on the disk. The images of the running
// version and of the one before it stay (a rollback then needs no download).
// Only images in this file are ever removed: not those the user pulled.
const imagesFile = "workload-images.json"

const imagesVersion = 1

// workloadImages are image ids.
type workloadImages struct {
	Current  []string `json:"current"`
	Previous []string `json:"previous"`
	// Old are the images to remove: of older versions, and of versions that
	// did not start.
	Old []string `json:"old"`
}

// images keeps imagesFile. Its methods run with the workloads lock held. They
// are best effort: what fails here never fails a deploy, and is tried again
// with the next one.
type images struct {
	store  *state.Store
	helper runtime.Caller
	log    *slog.Logger
}

func (i images) load() (map[string]workloadImages, error) {
	var raw struct {
		Workloads map[string]workloadImages `json:"workloads"`
	}
	_, err := i.store.Read(imagesFile, &raw)
	if err != nil && !errors.Is(err, fs.ErrNotExist) && !errors.Is(err, state.ErrCorrupt) {
		return nil, err
	}
	if raw.Workloads == nil {
		raw.Workloads = map[string]workloadImages{}
	}
	return raw.Workloads, nil
}

func (i images) save(all map[string]workloadImages) error {
	return i.store.Write(imagesFile, imagesVersion, struct {
		Workloads map[string]workloadImages `json:"workloads"`
	}{all})
}

// change edits the file.
func (i images) change(edit func(all map[string]workloadImages)) {
	all, err := i.load()
	if err == nil {
		edit(all)
		err = i.save(all)
	}
	if err != nil {
		i.warn("could not record the images of the workloads", "err", err)
	}
}

// inUse returns the images the workload's containers use now, none when unknown.
func (i images) inUse(ctx context.Context, it item) []string {
	if it.kind() != "docker" && it.kind() != "docker_compose" {
		return nil
	}
	in := installedFrom(it)
	var st helper.WorkloadState
	req := helper.WorkloadRequest{Kind: in.Kind, Key: in.Key, Name: in.Name}
	if err := i.helper.Call(ctx, "workload.inspect", req, &st); err != nil {
		i.warn("could not look up the images of a workload", "workload", in.Key, "err", err)
		return nil
	}
	var ids []string
	for _, c := range st.Containers {
		if c.ImageID != "" {
			ids = append(ids, c.ImageID)
		}
	}
	slices.Sort(ids)
	return slices.Compact(ids)
}

// remember records what runs before the first update this file knows of.
func (i images) remember(ctx context.Context, it item) {
	if all, err := i.load(); err != nil || len(all[it.key()].Current) > 0 {
		return
	}
	if now := i.inUse(ctx, it); len(now) > 0 {
		i.change(func(all map[string]workloadImages) {
			all[it.key()] = workloadImages{Current: now, Old: all[it.key()].Old}
		})
	}
}

// tried records the images of a version that was just started. Until settle
// says it works, they are images to remove.
func (i images) tried(ctx context.Context, it item) {
	if now := i.inUse(ctx, it); len(now) > 0 {
		i.change(func(all map[string]workloadImages) {
			w := all[it.key()]
			w.Old = union(w.Old, now)
			all[it.key()] = w
		})
	}
}

// settle makes what runs now the current version, and removes what is older
// than the version before it.
func (i images) settle(ctx context.Context, it item) {
	now := i.inUse(ctx, it)
	if len(now) == 0 {
		return
	}
	i.change(func(all map[string]workloadImages) {
		if w := all[it.key()]; !slices.Equal(now, w.Current) {
			all[it.key()] = workloadImages{Current: now, Previous: w.Current, Old: union(w.Old, w.Previous)}
		}
	})
	i.removeOld(ctx, false)
}

// forget removes the images of an uninstalled workload.
func (i images) forget(ctx context.Context, key string) {
	i.change(func(all map[string]workloadImages) {
		w := all[key]
		all[key] = workloadImages{Old: union(w.Old, union(w.Previous, w.Current))}
	})
	i.removeOld(ctx, false)
}

// removeOld removes every old image that no version to keep needs, and with
// previous also the images kept for a rollback. An image a container still
// uses stays in the file, for the next time. The file is written last: on a
// full disk that works only once the images are gone.
func (i images) removeOld(ctx context.Context, previous bool) {
	all, err := i.load()
	if err != nil {
		i.warn("could not read the images to remove", "err", err)
		return
	}
	var keep, old []string
	for key, w := range all {
		if previous {
			w.Old, w.Previous = union(w.Old, w.Previous), nil
			all[key] = w
		}
		keep = slices.Concat(keep, w.Current, w.Previous)
		old = append(old, w.Old...)
	}
	old = slices.DeleteFunc(union(old, nil), func(id string) bool { return slices.Contains(keep, id) })
	var reply helper.ImageRemoveReply
	if len(old) > 0 {
		ctx, cancel := context.WithTimeout(ctx, cleanTimeout)
		defer cancel()
		if err := i.helper.Call(ctx, "image.remove", helper.ImageRemoveRequest{Images: old}, &reply); err != nil {
			i.warn("could not remove old images", "err", err)
			return
		}
	}
	for key, w := range all {
		w.Old = slices.DeleteFunc(w.Old, func(id string) bool { return !slices.Contains(reply.Kept, id) })
		all[key] = w
		if len(w.Current)+len(w.Previous)+len(w.Old) == 0 {
			delete(all, key)
		}
	}
	if err := i.save(all); err != nil {
		i.warn("could not record the removed images", "err", err)
	}
}

func (i images) warn(msg string, args ...any) {
	if i.log != nil {
		i.log.Warn(msg, args...)
	}
}

// union returns the ids in a or b, sorted, each once.
func union(a, b []string) []string {
	out := slices.Concat(a, b)
	slices.Sort(out)
	return slices.Compact(out)
}
