package helper

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"

	"meteorcloud/meteorcli/internal/localrpc"
)

// systemd.install_bundle installs a systemd bundle: a zip with the unit at its
// root, named like the unit, and the files the unit runs (a script, a Python
// app, a binary, config). The files go into a directory only root can write,
//
//	AppsDir/<unit without .service>/
//	  current -> releases/<id>     the release the unit runs
//	  releases/<id>/...            this version's files (0644, or 0755 when executable)
//	  releases/<previous>/...      the version before, for a rollback
//
// so the unit refers to them at a path that does not change between versions
// (/opt/meteor/apps/<name>/current/bin/run.sh). Each file is checked against the
// list the agent sends from the signed spec (path, size, SHA-256, executable):
// anything else in the zip, a link, a device, a missing or changed file fails
// the install before the running version is touched. A new version is made
// current by replacing one symlink, then the unit is written and restarted as
// systemd.install_unit does.
//
// The unit runs as root unless it says otherwise: like install_unit this is
// root-equivalent by design, and the agent only asks for verified releases.

// DefaultAppsDir is where bundles are unpacked on a device.
const DefaultAppsDir = "/opt/meteor/apps"

const (
	appReleases = "releases"
	appCurrent  = "current"
	// Limits of a bundle, so a broken or hostile list cannot fill the disk.
	maxBundleFiles     = 2000
	maxBundleBytes     = 2 << 30
	maxBundlePath      = 255
	bundleReleaseIDLen = 16
)

// bundlePart is one name of a bundle path: no control characters, no ":" or "\".
var bundlePart = regexp.MustCompile(`^[A-Za-z0-9_@+=,.-][A-Za-z0-9_ @+=,.~-]*$`)

// UnitBundleFile is one entry of the signed spec's files list.
type UnitBundleFile struct {
	Path       string `json:"path"`
	Size       int64  `json:"size_bytes"`
	SHA256     string `json:"sha256"`
	Executable bool   `json:"executable,omitempty"`
}

// InstallBundleRequest is the params of systemd.install_bundle.
type InstallBundleRequest struct {
	// Name is the unit file name; the zip has the unit at its root under it.
	Name string `json:"name"`
	// Artifact is the downloaded zip, in the agent's artifacts directory.
	Artifact string `json:"artifact"`
	// Files are the bundle's files besides the unit, from the signed spec.
	Files []UnitBundleFile `json:"files"`
	// NoStart installs and enables without (re)starting.
	NoStart bool `json:"no_start"`
}

// InstallBundleReply is the answer of systemd.install_bundle.
type InstallBundleReply struct {
	InstallUnitReply
	// Dir is the directory current points into.
	Dir string `json:"dir"`
}

func auditInstallBundle(raw json.RawMessage) []any {
	var r InstallBundleRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"unit", r.Name, "artifact", r.Artifact, "files", len(r.Files), "no_start", r.NoStart}
}

func (r *InstallBundleRequest) validate() error {
	if err := checkUnitName(r.Name); err != nil {
		return err
	}
	if len(r.Files) == 0 || len(r.Files) > maxBundleFiles {
		return badRequest("a bundle has 1 to %d files besides the unit", maxBundleFiles)
	}
	seen := map[string]bool{}
	var total int64
	for _, f := range r.Files {
		if err := checkBundlePath(f.Path); err != nil {
			return err
		}
		if f.Path == r.Name {
			return badRequest("%s is the unit, not one of its files", f.Path)
		}
		if seen[f.Path] {
			return badRequest("%s is listed twice", f.Path)
		}
		seen[f.Path] = true
		if f.Size < 0 || f.Size > maxBundleBytes || !isSHA256(f.SHA256) {
			return badRequest("%s: invalid size or sha256", f.Path)
		}
		total += f.Size
	}
	if total > maxBundleBytes {
		return badRequest("the bundle's files are larger than %d bytes", int64(maxBundleBytes))
	}
	// "a" and "a/b" cannot both be files.
	for p := range seen {
		for dir := filepath.Dir(filepath.FromSlash(p)); dir != "."; dir = filepath.Dir(dir) {
			if seen[filepath.ToSlash(dir)] {
				return badRequest("%s is a file and a folder", filepath.ToSlash(dir))
			}
		}
	}
	return nil
}

// checkBundlePath accepts a relative path with "/" between names: no empty,
// "." or ".." part, nothing that leaves the bundle.
func checkBundlePath(p string) error {
	if p == "" || len(p) > maxBundlePath {
		return badRequest("a bundle path has 1 to %d characters", maxBundlePath)
	}
	for _, part := range strings.Split(p, "/") {
		if part == "." || part == ".." || !bundlePart.MatchString(part) || strings.HasSuffix(part, " ") {
			return badRequest("%q is not a bundle path", p)
		}
	}
	return nil
}

func isSHA256(s string) bool {
	if len(s) != 64 {
		return false
	}
	_, err := hex.DecodeString(s)
	return err == nil && strings.ToLower(s) == s
}

func (h Host) installBundle(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var req InstallBundleRequest
	if err := decode(raw, &req); err != nil {
		return nil, err
	}
	if err := req.validate(); err != nil {
		return nil, err
	}
	path, err := within(h.ArtifactsDir, req.Artifact, 1)
	if err != nil {
		return nil, err
	}
	zr, err := zip.OpenReader(path)
	if err != nil {
		return nil, badRequest("the bundle is not a zip: %v", err)
	}
	defer zr.Close()
	unit := InstallUnitRequest{Name: req.Name, NoStart: req.NoStart}
	if unit.Content, err = unitEntry(&zr.Reader, req.Name); err != nil {
		return nil, err
	}
	if err := unit.validate(); err != nil {
		return nil, err
	}
	sum, err := sha256File(path)
	if err != nil {
		return nil, err
	}
	app, err := h.appDir(req.Name, true)
	if err != nil {
		return nil, err
	}
	releases := filepath.Join(app, appReleases)
	id := sum[:bundleReleaseIDLen]
	target := filepath.Join(releases, id)
	// A release already there (a rollback, the same version again) is used
	// when it still holds exactly the signed files.
	if verifyBundle(target, req.Files) != nil {
		if err := unpackBundle(&zr.Reader, releases, target, req.Name, req.Files); err != nil {
			return nil, err
		}
	}
	previous := currentRelease(app)
	if err := pointCurrent(app, id); err != nil {
		return nil, err
	}
	// The release before stays for a rollback; older ones go.
	if previous != id {
		pruneBundles(releases, id, previous)
	}
	reply, err := h.applyUnit(ctx, unit)
	if err != nil {
		return nil, err
	}
	return InstallBundleReply{InstallUnitReply: reply, Dir: target}, nil
}

// unitEntry reads the zip's entry name, at the root: the unit file.
func unitEntry(zr *zip.Reader, name string) (string, error) {
	for _, f := range zr.File {
		if f.Name != name {
			continue
		}
		if !f.Mode().IsRegular() {
			return "", badRequest("the bundle's %s is not a regular file", name)
		}
		src, err := f.Open()
		if err != nil {
			return "", badRequest("the bundle's %s: %v", name, err)
		}
		data, err := io.ReadAll(io.LimitReader(src, maxUnitBytes+1))
		src.Close()
		if err != nil {
			return "", badRequest("the bundle's %s: %v", name, err)
		}
		return string(data), nil
	}
	return "", badRequest("the bundle has no %s at its root", name)
}

// appDir is AppsDir/<unit without .service>, created (with AppsDir) when
// create is set. A link in its place is refused: the helper only follows
// what it made itself.
func (h Host) appDir(unit string, create bool) (string, error) {
	if h.AppsDir == "" {
		return "", badRequest("this helper has no directory for systemd bundles")
	}
	dir := filepath.Join(h.AppsDir, strings.TrimSuffix(unit, ".service"))
	if !create {
		return dir, nil
	}
	if err := os.MkdirAll(h.AppsDir, 0o755); err != nil {
		return "", err
	}
	// Whoever could write to one of these could change what the unit runs as root.
	for i, d := range []string{filepath.Dir(h.AppsDir), h.AppsDir, dir, filepath.Join(dir, appReleases)} {
		if i > 1 {
			if err := os.Mkdir(d, 0o755); err != nil && !errors.Is(err, fs.ErrExist) {
				return "", err
			}
		}
		if err := ownDir(d); err != nil {
			return "", err
		}
	}
	return dir, nil
}

// ownDir accepts a real directory (not a link) owned by the helper's own
// user, that no one else may write to.
func ownDir(d string) error {
	st, err := os.Lstat(d)
	if err != nil {
		return err
	}
	if !st.IsDir() {
		return badRequest("%s is not a directory", d)
	}
	if sys, ok := st.Sys().(*syscall.Stat_t); !ok || int(sys.Uid) != os.Geteuid() {
		return badRequest("%s does not belong to the helper's user", d)
	}
	if st.Mode().Perm()&0o022 != 0 {
		return badRequest("%s can be written by others than its owner", d)
	}
	return nil
}

// removeAppDir deletes the files of the unit's bundle, if it had one.
func (h Host) removeAppDir(unit string) error {
	if h.AppsDir == "" {
		return nil
	}
	dir, err := h.appDir(unit, false)
	if err != nil {
		return err
	}
	if err := os.RemoveAll(dir); err != nil {
		return fmt.Errorf("remove %s: %w", dir, err)
	}
	return nil
}

// currentRelease is the release id app/current points at, "" for none.
func currentRelease(app string) string {
	dest, err := os.Readlink(filepath.Join(app, appCurrent))
	if err != nil {
		return ""
	}
	if dir, id, ok := strings.Cut(filepath.ToSlash(dest), "/"); ok && dir == appReleases && !strings.Contains(id, "/") {
		return id
	}
	return ""
}

// pointCurrent replaces app/current with a link to releases/id, in one rename.
func pointCurrent(app, id string) error {
	link := filepath.Join(app, appCurrent)
	tmp := filepath.Join(app, ".current.new")
	if err := os.Remove(tmp); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := os.Symlink(filepath.Join(appReleases, id), tmp); err != nil {
		return err
	}
	if err := os.Rename(tmp, link); err != nil {
		os.Remove(tmp)
		return err
	}
	return nil
}

// pruneBundles keeps the current release and the one before it.
func pruneBundles(releases, keep, previous string) {
	entries, err := os.ReadDir(releases)
	if err != nil {
		return
	}
	for _, e := range entries {
		if name := e.Name(); name != keep && name != previous {
			_ = os.RemoveAll(filepath.Join(releases, name))
		}
	}
}

// unpackBundle writes the listed files into a new directory next to target,
// checking each while it is written, and renames it into place. The unit
// entry is skipped; anything else not on the list fails it.
func unpackBundle(zr *zip.Reader, releases, target, unit string, files []UnitBundleFile) error {
	want := make(map[string]UnitBundleFile, len(files))
	for _, f := range files {
		want[f.Path] = f
	}
	tmp, err := os.MkdirTemp(releases, ".unpack-")
	if err != nil {
		return err
	}
	ok := false
	defer func() {
		if !ok {
			os.RemoveAll(tmp)
		}
	}()
	seen := map[string]bool{}
	for _, zf := range zr.File {
		if zf.Name == unit {
			continue
		}
		if strings.HasSuffix(zf.Name, "/") && zf.Mode().IsDir() {
			continue // folders are made for the files in them
		}
		f, listed := want[zf.Name]
		if !listed {
			return badRequest("bundle file %q is not in the signed file list", zf.Name)
		}
		if seen[f.Path] {
			return badRequest("bundle file %s is in the zip twice", f.Path)
		}
		seen[f.Path] = true
		if !zf.Mode().IsRegular() {
			return badRequest("bundle file %s is not a regular file", f.Path)
		}
		if err := writeBundleFile(zf, filepath.Join(tmp, filepath.FromSlash(f.Path)), f); err != nil {
			return err
		}
	}
	if len(seen) != len(want) {
		return badRequest("the bundle is missing %d of its files", len(want)-len(seen))
	}
	// Folders 0755 whatever the umask: a unit with User= reads through them.
	err = filepath.WalkDir(tmp, func(p string, d fs.DirEntry, err error) error {
		if err == nil && d.IsDir() {
			err = os.Chmod(p, 0o755)
		}
		return err
	})
	if err != nil {
		return err
	}
	if err := os.RemoveAll(target); err != nil {
		return err
	}
	if err := os.Rename(tmp, target); err != nil {
		return err
	}
	ok = true
	return nil
}

// writeBundleFile writes one zip entry to dest (which must not exist yet),
// at most the signed size, and checks its size and SHA-256.
func writeBundleFile(zf *zip.File, dest string, f UnitBundleFile) error {
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil {
		return err
	}
	src, err := zf.Open()
	if err != nil {
		return badRequest("bundle file %s: %v", f.Path, err)
	}
	defer src.Close()
	out, err := os.OpenFile(dest, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, 0o600)
	if err != nil {
		return err
	}
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(out, h), io.LimitReader(src, f.Size+1))
	if err != nil {
		out.Close()
		return badRequest("bundle file %s: %v", f.Path, err)
	}
	if n != f.Size || hex.EncodeToString(h.Sum(nil)) != f.SHA256 {
		out.Close()
		return badRequest("bundle file %s does not match its signed checksum", f.Path)
	}
	if err := out.Chmod(fileMode(f)); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

func fileMode(f UnitBundleFile) fs.FileMode {
	if f.Executable {
		return 0o755
	}
	return 0o644
}

// verifyBundle reports whether dir holds exactly the listed files, each a
// regular file of the signed size, SHA-256 and mode.
func verifyBundle(dir string, files []UnitBundleFile) error {
	want := make(map[string]UnitBundleFile, len(files))
	for _, f := range files {
		want[f.Path] = f
	}
	st, err := os.Lstat(dir)
	if err != nil {
		return err
	}
	if !st.IsDir() {
		return fmt.Errorf("%s is not a directory", dir)
	}
	seen := 0
	err = filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if p == dir {
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		if d.IsDir() {
			if info.Mode().Perm() != 0o755 {
				return fmt.Errorf("%s has mode %v", p, info.Mode().Perm())
			}
			return nil
		}
		rel, _ := filepath.Rel(dir, p)
		f, listed := want[filepath.ToSlash(rel)]
		if !listed || !info.Mode().IsRegular() || info.Size() != f.Size || info.Mode().Perm() != fileMode(f) {
			return fmt.Errorf("%s is not as signed", rel)
		}
		sum, err := sha256File(p)
		if err != nil {
			return err
		}
		if sum != f.SHA256 {
			return fmt.Errorf("%s does not match its checksum", rel)
		}
		seen++
		return nil
	})
	if err != nil {
		return err
	}
	if seen != len(want) {
		return fmt.Errorf("%d files are missing", len(want)-seen)
	}
	return nil
}

func sha256File(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}
