package osengine

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

// ImageFile is where an A/B image describes itself. It lives in the root
// filesystem, so it changes with the slot: it always describes the OS that
// runs. A device without it is a stock (single root) device: app deploys only.
const ImageFile = "/usr/lib/meteorcli/os-image.json"

// Image is os-image.json, written by the image build (packaging/os-image).
type Image struct {
	// Engine is mender or kairos.
	Engine string `json:"engine"`
	// ArtifactName is this OS release's name, the same as the release's
	// spec.artifact_name (and the Mender artifact name).
	ArtifactName string `json:"artifact_name"`
	// Version is the human version (2026.12.0).
	Version string `json:"version,omitempty"`
	// Board is the board the image was built for (raspberrypi4_64).
	Board string `json:"board,omitempty"`
}

var (
	engineRe       = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`)
	artifactNameRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$`)
)

// ValidArtifactName reports whether s may be an OS release name.
func ValidArtifactName(s string) bool { return artifactNameRe.MatchString(s) }

// ErrNoImage means the device is not an A/B device.
var ErrNoImage = errors.New("not an A/B OS image (no " + ImageFile + ", not Kairos)")

// LoadImage reads os-image.json under root. Without it, a stock Kairos install
// (meteorcli added after the OS) is still an A/B device: see kairosImage. It
// fails with ErrNoImage when the device is neither.
func LoadImage(root string) (Image, error) {
	data, err := os.ReadFile(filepath.Join(root, ImageFile))
	if errors.Is(err, fs.ErrNotExist) {
		if img, ok := kairosImage(root); ok {
			return img, nil
		}
		return Image{}, ErrNoImage
	}
	if err != nil {
		return Image{}, err
	}
	var img Image
	if err := json.Unmarshal(data, &img); err != nil {
		return Image{}, fmt.Errorf("%s: %w", ImageFile, err)
	}
	if !engineRe.MatchString(img.Engine) {
		return Image{}, fmt.Errorf("%s: invalid engine %q", ImageFile, img.Engine)
	}
	if img.ArtifactName != "" && !artifactNameRe.MatchString(img.ArtifactName) {
		return Image{}, fmt.Errorf("%s: invalid artifact_name %q", ImageFile, img.ArtifactName)
	}
	return img, nil
}

// Kairos describes itself in /etc/kairos-release (Kairos 3); older releases put
// the same KAIROS_* keys in /etc/os-release. https://kairos.io/docs/reference/configuration/
var kairosReleaseFiles = []string{"/etc/kairos-release", "/etc/os-release"}

// kairosBoards maps KAIROS_MODEL to the board names our image builds use
// (packaging/os-image/kairos/Dockerfile BOARD).
var kairosBoards = map[string]string{"rpi3": "raspberrypi3_64", "rpi4": "raspberrypi4_64"}

var nameJunkRe = regexp.MustCompile(`[^A-Za-z0-9._+-]+`)

// kairosImage describes a stock Kairos install from its release file: the
// running OS is named by KAIROS_ARTIFACT (or KAIROS_IMAGE_LABEL, or the
// flavor and version), so an OS update's artifact_name must match that name
// for the agent to call the new OS booted.
func kairosImage(root string) (Image, bool) {
	for _, name := range kairosReleaseFiles {
		data, err := os.ReadFile(filepath.Join(root, name))
		if err != nil {
			continue
		}
		kv := parseOSRelease(string(data))
		version := firstNonEmpty(kv["KAIROS_VERSION"], kv["KAIROS_RELEASE"])
		if kv["KAIROS_ID"] == "" && version == "" && kv["KAIROS_FLAVOR"] == "" {
			continue
		}
		img := Image{Engine: Kairos}
		for _, n := range []string{kv["KAIROS_ARTIFACT"], kv["KAIROS_IMAGE_LABEL"], joinNonEmpty("kairos", kv["KAIROS_FLAVOR"], version)} {
			if n = strings.Trim(nameJunkRe.ReplaceAllString(n, "-"), "-._+"); artifactNameRe.MatchString(n) {
				img.ArtifactName = n
				break
			}
		}
		if v := strings.TrimPrefix(version, "v"); versionRe.MatchString(v) {
			img.Version = v
		}
		model := kv["KAIROS_MODEL"]
		if b, ok := kairosBoards[model]; ok {
			img.Board = b
		} else if model != "" && model != "generic" && boardRe.MatchString(model) {
			img.Board = model
		} else if arch := kv["KAIROS_TARGETARCH"]; boardRe.MatchString(arch) {
			img.Board = arch
		}
		return img, true
	}
	return Image{}, false
}

var (
	versionRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$`)
	boardRe   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
)

// parseOSRelease reads KEY=value lines (os-release(5)), quotes removed.
func parseOSRelease(s string) map[string]string {
	kv := map[string]string{}
	for _, line := range strings.Split(s, "\n") {
		k, v, ok := strings.Cut(strings.TrimSpace(line), "=")
		if !ok || strings.HasPrefix(k, "#") {
			continue
		}
		v = strings.TrimSpace(v)
		if len(v) >= 2 && (v[0] == '"' || v[0] == '\'') && v[len(v)-1] == v[0] {
			v = v[1 : len(v)-1]
		}
		kv[k] = v
	}
	return kv
}

func firstNonEmpty(s ...string) string {
	for _, v := range s {
		if v != "" {
			return v
		}
	}
	return ""
}

func joinNonEmpty(parts ...string) string {
	var out []string
	for _, p := range parts {
		if p != "" {
			out = append(out, p)
		}
	}
	if len(out) < 2 {
		return ""
	}
	return strings.Join(out, "-")
}
