package osengine

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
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
var ErrNoImage = errors.New("not an A/B OS image (no " + ImageFile + ")")

// LoadImage reads os-image.json under root. It fails with ErrNoImage when the
// file is missing.
func LoadImage(root string) (Image, error) {
	data, err := os.ReadFile(filepath.Join(root, ImageFile))
	if errors.Is(err, fs.ErrNotExist) {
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
