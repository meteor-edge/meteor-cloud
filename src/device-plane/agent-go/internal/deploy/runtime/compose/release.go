package compose

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"meteorcloud/meteorcli/internal/deploy/runtime"
)

// Stack bundles (spec.files): the zip is unpacked into its own release
// directory, checked file by file against the signed spec, and only then made
// current by swapping one symlink. The project directory keeps
//
//	compose.yaml -> releases/<id>/compose.yaml
//	releases/<id>/...        this version's files (0644, directories 0755)
//	releases/<previous>/...  the version before, for a rollback
//
// The helper resolves the symlink, so Compose runs with the release directory
// as its project directory: "./nginx.conf" mounts this release's copy. A new
// version's files have new paths, so Compose recreates the services that mount
// them, and the version before stays untouched until the new one is current.
const releasesDir = "releases"

// bundleFile is one entry of spec.files.
type bundleFile struct {
	Path   string
	Size   int64
	SHA256 string
}

// bundleFiles reads spec.files; ok is false when the spec has none (an
// uploaded Compose file or zip from before stack bundles).
func bundleFiles(spec runtime.Spec) (files []bundleFile, ok bool, err error) {
	list, isList := spec["files"].([]any)
	if !isList || len(list) == 0 {
		return nil, false, nil
	}
	for _, e := range list {
		m, _ := e.(map[string]any)
		path, _ := m["path"].(string)
		sum, _ := m["sha256"].(string)
		// json.Number from the server, float64 from the applied state (a rollback).
		size, numErr := strconv.ParseFloat(runtime.Stringify(m["size_bytes"]), 64)
		if path == "" || len(sum) != 64 || numErr != nil || size < 0 || size != float64(int64(size)) {
			return nil, true, runtime.Failf("Invalid stack file entry in spec.files.")
		}
		files = append(files, bundleFile{Path: path, Size: int64(size), SHA256: strings.ToLower(sum)})
	}
	return files, true, nil
}

// materializeRelease puts a stack bundle into dir/releases/<id> and points
// dir/compose.yaml at it. Nothing the running version uses changes until the
// new release is complete and verified. It returns dir/compose.yaml.
func materializeRelease(artifact, dir string, files []bundleFile) (string, error) {
	sum, err := fileSHA256(artifact)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", runtime.Failf("Compose artifact not found: %s", artifact)
		}
		return "", fmt.Errorf("compose artifact: %w", err)
	}
	id := sum[:16]
	root := filepath.Join(dir, releasesDir)
	if err := mkdirShared(dir, root); err != nil {
		return "", err
	}
	target := filepath.Join(root, id)
	// A release is reused only when its compose.yaml is still the bundle's
	// (the files are checked against spec.files).
	if verifyRelease(target, files) != nil || !sameCompose(artifact, filepath.Join(target, "compose.yaml")) {
		if err := unpackRelease(artifact, root, target, files); err != nil {
			return "", err
		}
	}
	link := filepath.Join(dir, "compose.yaml")
	tmp := filepath.Join(dir, ".compose.yaml.new")
	_ = os.Remove(tmp)
	if err := os.Symlink(filepath.Join(releasesDir, id, "compose.yaml"), tmp); err != nil {
		return "", fmt.Errorf("compose release: %w", err)
	}
	// Compose files a plain release left behind would be picked over the link.
	for _, name := range composeNames {
		if name == "compose.yaml" {
			continue
		}
		if err := os.Remove(filepath.Join(dir, name)); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return "", fmt.Errorf("compose artifact: %w", err)
		}
	}
	if err := os.Rename(tmp, link); err != nil {
		os.Remove(tmp)
		return "", fmt.Errorf("compose release: %w", err)
	}
	// Older releases go only once this one is up (releaseUp): until then a
	// running service may still mount any of them.
	return link, nil
}

// runningMarker, in releases/ (which no legacy zip may write), names the
// release the services were last brought up on (missing: none).
const runningMarker = ".running"

// releaseUp records that compose up succeeded on release id ("" for a plain
// Compose file or legacy zip) and prunes what no service can mount any more:
// it keeps id and the release that ran before it, for a rollback. A plain
// file needs no release, so all go.
func releaseUp(dir, id string) error {
	root := filepath.Join(dir, releasesDir)
	marker := filepath.Join(root, runningMarker)
	if id == "" {
		if err := os.RemoveAll(root); err != nil {
			return fmt.Errorf("compose release: %w", err)
		}
		return nil
	}
	data, _ := os.ReadFile(marker)
	before := strings.TrimSpace(string(data))
	// The same version brought up again: keep what is there, the release
	// before included, rather than guess which one it was.
	if before == id {
		return nil
	}
	pruneReleases(root, id, before)
	if err := os.WriteFile(marker, []byte(id+"\n"), 0o600); err != nil {
		return fmt.Errorf("compose release: %w", err)
	}
	return nil
}

// currentRelease is the release id dir/compose.yaml points at, "" for none.
func currentRelease(link string) string {
	dest, err := os.Readlink(link)
	if err != nil {
		return ""
	}
	parts := strings.Split(filepath.ToSlash(dest), "/")
	if len(parts) == 3 && parts[0] == releasesDir && parts[2] == "compose.yaml" {
		return parts[1]
	}
	return ""
}

// pruneReleases keeps the current release and the one before it.
func pruneReleases(root, keep, previous string) {
	entries, err := os.ReadDir(root)
	if err != nil {
		return
	}
	for _, e := range entries {
		if name := e.Name(); name != keep && name != previous && name != runningMarker {
			_ = os.RemoveAll(filepath.Join(root, name))
		}
	}
}

// unpackRelease unzips into a temporary directory next to target, checks it,
// and renames it into place.
func unpackRelease(artifact, root, target string, files []bundleFile) error {
	zr, err := zip.OpenReader(artifact)
	if err != nil {
		return runtime.Failf("Stack bundle is not a zip: %v", err)
	}
	defer zr.Close()
	tmp, err := os.MkdirTemp(root, ".unpack-")
	if err != nil {
		return fmt.Errorf("compose release: %w", err)
	}
	ok := false
	defer func() {
		if !ok {
			os.RemoveAll(tmp)
		}
	}()
	if err := os.Chmod(tmp, 0o755); err != nil {
		return fmt.Errorf("compose release: %w", err)
	}
	if err := unzip(&zr.Reader, tmp); err != nil {
		return err
	}
	if err := verifyRelease(tmp, files); err != nil {
		return err
	}
	if err := os.RemoveAll(target); err != nil {
		return fmt.Errorf("compose release: %w", err)
	}
	if err := os.Rename(tmp, target); err != nil {
		return fmt.Errorf("compose release: %w", err)
	}
	ok = true
	return nil
}

// verifyRelease checks that dir holds compose.yaml and exactly the listed
// files, each a regular file of the signed size and SHA-256.
func verifyRelease(dir string, files []bundleFile) error {
	want := map[string]bundleFile{}
	for _, f := range files {
		want[filepath.FromSlash(f.Path)] = f
	}
	if st, err := os.Lstat(filepath.Join(dir, "compose.yaml")); err != nil || !st.Mode().IsRegular() {
		return runtime.Failf("Stack bundle has no compose.yaml.")
	}
	seen := 0
	err := filepath.WalkDir(dir, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(dir, path)
		if d.IsDir() || rel == "compose.yaml" {
			return nil
		}
		f, listed := want[rel]
		if !listed {
			return runtime.Failf("Stack bundle file %s is not in the signed file list.", filepath.ToSlash(rel))
		}
		if !d.Type().IsRegular() {
			return runtime.Failf("Stack bundle file %s is not a regular file.", f.Path)
		}
		sum, err := fileSHA256(path)
		if err != nil {
			return err
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		if info.Size() != f.Size || sum != f.SHA256 {
			return runtime.Failf("Stack bundle file %s does not match its signed checksum.", f.Path)
		}
		seen++
		return nil
	})
	if err != nil {
		return err
	}
	if seen != len(want) {
		return runtime.Failf("Stack bundle is missing %d of its files.", len(want)-seen)
	}
	return nil
}

// sameCompose says whether path holds the bundle's own compose.yaml.
func sameCompose(artifact, path string) bool {
	zr, err := zip.OpenReader(artifact)
	if err != nil {
		return false
	}
	defer zr.Close()
	for _, f := range zr.File {
		if f.Name != "compose.yaml" {
			continue
		}
		src, err := f.Open()
		if err != nil {
			return false
		}
		want, err := io.ReadAll(io.LimitReader(src, maxBundleBytes))
		src.Close()
		if err != nil {
			return false
		}
		got, err := os.ReadFile(path)
		return err == nil && bytes.Equal(got, want)
	}
	return false
}

func fileSHA256(path string) (string, error) {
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
