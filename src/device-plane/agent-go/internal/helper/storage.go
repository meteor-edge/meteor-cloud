package helper

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"

	"meteorcloud/meteorcli/internal/localrpc"
)

// Keeping a small disk from filling up: how much space there is, caps on the
// logs, and removing images and logs nobody needs. Nothing here removes a
// container, a volume or an app's files.

const (
	mib = 1 << 20
	gib = 1 << 30
)

// dockerRoot is where Docker keeps its data when it does not say.
const dockerRoot = "/var/lib/docker"

var imageIDRe = regexp.MustCompile(`^sha256:[a-f0-9]{64}$`)

// logCaps are the limits of the logs on a disk of one size. Logs rotate: at
// the limit the oldest lines go, new ones are always written.
type logCaps struct {
	// Of each container.
	fileSize string
	files    string
	// Of the whole systemd journal.
	journal string
}

func capsFor(total uint64) logCaps {
	switch {
	case total < 16*gib:
		return logCaps{fileSize: "10m", files: "3", journal: "100M"}
	case total < 64*gib:
		return logCaps{fileSize: "20m", files: "5", journal: "200M"}
	}
	return logCaps{fileSize: "50m", files: "5", journal: "500M"}
}

// StorageDisk is the answer of storage.disk: the disk Docker's data is on
// (the system disk without Docker).
type StorageDisk struct {
	Path  string `json:"path"`
	Free  uint64 `json:"free"`
	Used  uint64 `json:"used"`
	Total uint64 `json:"total"`
}

func (h Host) storageDisk(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	if err := decode(raw, &struct{}{}); err != nil {
		return nil, err
	}
	_, root := h.dockerInfo(ctx)
	return diskOf(root)
}

// dockerInfo returns Docker's default log driver and its data directory.
func (h Host) dockerInfo(ctx context.Context) (logDriver, root string) {
	lines, err := h.dockerLines(ctx, "info", "--format", "{{.LoggingDriver}} {{.DockerRootDir}}")
	if err != nil || len(lines) == 0 {
		return "", dockerRoot
	}
	logDriver, root, _ = strings.Cut(lines[0], " ")
	if !filepath.IsAbs(root) {
		root = dockerRoot
	}
	return logDriver, root
}

// diskOf measures the disk path is on; the system disk when there is no path.
func diskOf(path string) (StorageDisk, error) {
	var s syscall.Statfs_t
	err := syscall.Statfs(path, &s)
	if errors.Is(err, fs.ErrNotExist) {
		path = "/"
		err = syscall.Statfs(path, &s)
	}
	if err != nil {
		return StorageDisk{}, fmt.Errorf("disk of %s: %w", path, err)
	}
	size := uint64(s.Bsize)
	// Bavail, not Bfree: the agent cannot write into root's reserve.
	return StorageDisk{Path: path, Free: s.Bavail * size, Used: (s.Blocks - s.Bfree) * size, Total: s.Blocks * size}, nil
}

// containerLogCaps returns the log limits for a new container. ok is false
// when the operator set up Docker's logs themselves.
func (h Host) containerLogCaps(ctx context.Context) (caps logCaps, ok bool) {
	driver, root := h.dockerInfo(ctx)
	if driver != "json-file" { // Docker's default, without any limit
		return logCaps{}, false
	}
	if conf, err := os.ReadFile(h.DockerConf); err == nil && bytes.Contains(conf, []byte(`"log-`)) {
		return logCaps{}, false // log-driver or log-opts
	}
	disk, err := diskOf(root)
	return capsFor(disk.Total), err == nil
}

// composeLogCaps writes a compose file that caps the logs of every service
// without `logging:` of its own, and returns its path ("" when none needs it).
// base is `compose -p P -f F ...`. A project Compose cannot read gets no file:
// `up` says what is wrong with it.
func (h Host) composeLogCaps(ctx context.Context, base []string) (string, error) {
	caps, ok := h.containerLogCaps(ctx)
	if !ok {
		return "", nil
	}
	var out bytes.Buffer
	if err := h.engineStream(ctx, &out, append(base[:len(base):len(base)], "config", "--format", "json")...); err != nil {
		return "", nil
	}
	var project struct {
		Services map[string]struct {
			Logging json.RawMessage `json:"logging"`
		} `json:"services"`
	}
	if json.Unmarshal(out.Bytes(), &project) != nil {
		return "", nil
	}
	logging := map[string]any{"logging": map[string]any{
		"driver": "local", "options": map[string]string{"max-size": caps.fileSize, "max-file": caps.files}}}
	services := map[string]any{}
	for name, s := range project.Services {
		if s.Logging == nil {
			services[name] = logging
		}
	}
	if len(services) == 0 {
		return "", nil
	}
	data, err := json.Marshal(map[string]any{"services": services}) // JSON is valid YAML
	if err != nil {
		return "", err
	}
	f, err := os.CreateTemp(h.TempDir, "meteorcli-logs-*.json")
	if err != nil {
		return "", err
	}
	_, werr := f.Write(data)
	if err := errors.Join(werr, f.Close()); err != nil {
		os.Remove(f.Name())
		return "", err
	}
	return f.Name(), nil
}

// journalConf is the drop-in storage.cap_journal writes, in JournalConfDir.
const journalConf = "50-meteorcli.conf"

var journalLimitRe = regexp.MustCompile(`(?m)^\s*(SystemMaxUse|MaxRetentionSec)\s*=`)

// operatorCapsJournal reports whether the device has journal limits of its own.
func (h Host) operatorCapsJournal() bool {
	files, _ := filepath.Glob(filepath.Join(h.JournalConfDir, "*.conf"))
	files = append(files, strings.TrimSuffix(h.JournalConfDir, ".d")) // journald.conf
	for _, f := range files {
		if data, err := os.ReadFile(f); err == nil && filepath.Base(f) != journalConf && journalLimitRe.Match(data) {
			return true
		}
	}
	return false
}

// storageCapJournal caps the systemd journal by size and age, unless the
// operator set limits. It does nothing when the cap is already there.
func (h Host) storageCapJournal(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	if err := decode(raw, &struct{}{}); err != nil {
		return nil, err
	}
	path := filepath.Join(h.JournalConfDir, journalConf)
	if h.operatorCapsJournal() {
		if os.Remove(path) != nil { // never written, or gone already
			return nil, nil
		}
		_, err := h.Run(ctx, "systemctl", "try-restart", "systemd-journald.service")
		return nil, err
	}
	disk, err := diskOf("/var/log")
	if err != nil {
		return nil, err
	}
	want := "# Written by meteorcli. To change it, add a file that sorts after this one.\n" +
		"[Journal]\nSystemMaxUse=" + capsFor(disk.Total).journal + "\nMaxRetentionSec=14day\n"
	if have, err := os.ReadFile(path); err == nil && string(have) == want {
		return nil, nil
	}
	if err := os.MkdirAll(h.JournalConfDir, 0o755); err != nil {
		return nil, err
	}
	if err := os.WriteFile(path, []byte(want), 0o644); err != nil {
		return nil, err
	}
	if _, err := h.Run(ctx, "systemctl", "try-restart", "systemd-journald.service"); err != nil {
		os.Remove(path) // try again next time
		return nil, err
	}
	return nil, nil
}

// ImageRemoveRequest is the params of image.remove: image ids.
type ImageRemoveRequest struct {
	Images []string `json:"images"`
}

// ImageRemoveReply lists the images that stay because something uses them.
type ImageRemoveReply struct {
	Kept []string `json:"kept"`
}

func auditImageRemove(raw json.RawMessage) []any {
	var r ImageRemoveRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"images", r.Images}
}

func (h Host) imageRemove(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r ImageRemoveRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	for _, id := range r.Images {
		if !imageIDRe.MatchString(id) {
			return nil, badRequest("%q is not an image id", id)
		}
	}
	reply := ImageRemoveReply{Kept: []string{}}
	for _, id := range r.Images {
		if why := h.removeImage(ctx, id); why != "" {
			reply.Kept = append(reply.Kept, id)
		}
	}
	return reply, nil
}

// removeImage deletes an image no container uses, or says why it stays. An
// image that is gone already is fine. An untagged image it was built on stays
// too: it may be the one kept for a rollback.
func (h Host) removeImage(ctx context.Context, id string) (why string) {
	if why := h.inUse(ctx, "ancestor="+id, "another container uses it"); why != "" {
		return why
	}
	out, err := h.engineRun(ctx, "image", "rm", "-f", "--no-prune", id)
	if err != nil && !strings.Contains(strings.ToLower(string(out)), "no such image") {
		return firstLine(string(out) + " " + err.Error())
	}
	return ""
}

// StorageCleanRequest is the params of storage.clean.
type StorageCleanRequest struct {
	// Images also removes every image no container uses, and then all of the
	// build cache (asked for by a user).
	Images bool `json:"images"`
}

// StorageCleanReply says how many bytes storage.clean freed.
type StorageCleanReply struct {
	Freed uint64 `json:"freed"`
}

func auditStorageClean(raw json.RawMessage) []any {
	var r StorageCleanRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"images", r.Images}
}

// storageClean frees what is safe to remove on any device: Docker's build
// cache and all but the newest 50 MB of the journal.
func (h Host) storageClean(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r StorageCleanRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	driver, docker := h.dockerInfo(ctx)
	before := freeOn("/", "/var/log", docker)
	_, err := h.Run(ctx, "journalctl", "--rotate", "--vacuum-size=50M")
	if driver != "" || h.hasDocker() { // when Docker is only down, this fails and says so
		prune := []string{"builder", "prune", "-f"}
		if r.Images {
			// Before the build cache: the cache of an image that exists stays.
			_, ierr := h.engineRun(ctx, "image", "prune", "-a", "-f")
			err = errors.Join(err, ierr)
			prune = append(prune, "-a")
		}
		_, derr := h.engineRun(ctx, prune...)
		err = errors.Join(err, derr)
	}
	if err != nil {
		return nil, err
	}
	after := freeOn("/", "/var/log", docker)
	return StorageCleanReply{Freed: max(after, before) - before}, nil
}

// freeOn adds up the free space of the disks the paths are on, each disk once.
func freeOn(paths ...string) (free uint64) {
	for i, path := range paths {
		if slices.ContainsFunc(paths[:i], func(p string) bool { return sameDisk(p, path) }) {
			continue
		}
		disk, _ := diskOf(path)
		free += disk.Free
	}
	return free
}
