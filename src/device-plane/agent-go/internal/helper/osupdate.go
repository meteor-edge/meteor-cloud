package helper

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"meteorcloud/meteorcli/internal/localrpc"
	"meteorcloud/meteorcli/internal/osengine"
)

// OS update operations (A/B, docs/fleet/os-updates.md). The helper validates
// the request and runs `meteorcli os exec` in a transient unit: the engine
// (mender-update, kairos-agent) needs raw block devices, mounts and the boot
// environment, which this helper's own sandbox rightly forbids. One fixed unit
// name per operation, so systemd refuses a second install while one runs.

// OSUnitPrefix names the transient units (meteorcli-os-install.service, ...).
const OSUnitPrefix = "meteorcli-os-"

// Timeouts of the os.* operations; install writes a whole root filesystem.
const (
	osInstallTimeout = osengine.InstallTimeout
	osShortTimeout   = osengine.ShortTimeout
)

// artifactIDRe matches the control plane's artifact ids (as api.ValidArtifactID).
var artifactIDRe = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]{0,63}$`)

var sha256Re = regexp.MustCompile(`^[a-f0-9]{64}$`)

// OSRequest is the params of every os.* operation. Engine must be the image's
// engine: a release for another engine is refused here too.
type OSRequest struct {
	Engine string `json:"engine"`
	// ArtifactID and SHA256: a downloaded image in the agent's artifacts directory (Mender).
	ArtifactID string `json:"artifact_id,omitempty"`
	SHA256     string `json:"sha256,omitempty"`
	// OCIRef and the pull credential: an image the engine pulls (Kairos). Password is secret.
	OCIRef   string `json:"oci_ref,omitempty"`
	Username string `json:"username,omitempty"`
	Password string `json:"password,omitempty"`
}

// osUnitProperties sandbox what the engine does not need. The engine writes
// block devices and the bootloader environment, so the filesystem and devices
// stay reachable; see docs/fleet/os-updates.md ("Engine sandbox").
var osUnitProperties = []string{
	"ProtectHome=yes",
	"PrivateTmp=yes",
	"NoNewPrivileges=yes",
	"ProtectKernelModules=yes",
	"ProtectKernelLogs=yes",
	"ProtectControlGroups=yes",
	"RestrictRealtime=yes",
	"RestrictSUIDSGID=yes",
	"LockPersonality=yes",
}

func auditOS(raw json.RawMessage) []any {
	var r OSRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"engine", r.Engine, "artifact_id", r.ArtifactID, "oci_ref", r.OCIRef}
}

func (h Host) osState(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	return h.osRun(ctx, raw, osengine.OpState)
}

func (h Host) osInstall(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	return h.osRun(ctx, raw, osengine.OpInstall)
}

func (h Host) osCommit(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	return h.osRun(ctx, raw, osengine.OpCommit)
}

func (h Host) osRollback(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	return h.osRun(ctx, raw, osengine.OpRollback)
}

// osRun validates req for op, then runs the engine and returns its Response.
func (h Host) osRun(ctx context.Context, raw json.RawMessage, op string) (any, error) {
	var req OSRequest
	if err := decode(raw, &req); err != nil {
		return nil, err
	}
	img, err := osengine.LoadImage(h.OSRoot)
	if errors.Is(err, osengine.ErrNoImage) {
		return nil, localrpc.Errorf(localrpc.CodeBadRequest, "this device has no A/B OS image")
	}
	if err != nil {
		return nil, err
	}
	if req.Engine != "" && req.Engine != img.Engine {
		return nil, localrpc.Errorf(localrpc.CodeBadRequest, "this device's OS engine is %s, not %s", img.Engine, req.Engine)
	}
	src := osengine.Source{}
	if op == osengine.OpInstall {
		if src, err = h.osSource(req); err != nil {
			return nil, err
		}
	} else if req.ArtifactID != "" || req.OCIRef != "" || req.Password != "" {
		return nil, localrpc.Errorf(localrpc.CodeBadRequest, "os.%s takes no image", op)
	}
	stdin, _ := json.Marshal(osengine.Request{Op: op, Source: src})
	bin := h.UpdaterBin
	if bin == "" {
		bin = defaultBin
	}
	limit := osShortTimeout
	if op == osengine.OpInstall {
		limit = osInstallTimeout
	}
	// An earlier run of this operation is still going (its caller stopped
	// waiting, or the agent restarted): say so instead of failing to start a
	// second unit; the caller looks again later.
	if h.Run != nil {
		out, _ := h.Run(ctx, "systemctl", "is-active", OSUnitPrefix+op+".service")
		if st := strings.TrimSpace(string(out)); st == "active" || st == "activating" {
			return nil, localrpc.Errorf(localrpc.CodeRunning, "the OS engine's %s is still running", op)
		}
	}
	args := []string{"--unit=" + OSUnitPrefix + op, "--collect", "--wait", "--pipe", "--quiet",
		"--property=Description=meteorcli OS engine (" + op + ")",
		fmt.Sprintf("--property=RuntimeMaxSec=%d", int(limit.Seconds()))}
	for _, p := range osUnitProperties {
		args = append(args, "--property="+p)
	}
	args = append(args, "--", bin, "os", "exec")
	out, runErr := h.RunInput(ctx, stdin, "systemd-run", args...)
	resp, perr := parseOSResponse(out)
	if perr != nil {
		if runErr != nil {
			return nil, runErr
		}
		return nil, perr
	}
	return resp, nil
}

// osSource turns an install request into the engine's source: a file only
// from the agent's artifacts directory (a name, never a path), or a pinned image.
func (h Host) osSource(req OSRequest) (osengine.Source, error) {
	switch {
	case req.ArtifactID != "" && req.OCIRef != "":
		return osengine.Source{}, localrpc.Errorf(localrpc.CodeBadRequest, "give artifact_id or oci_ref, not both")
	case req.ArtifactID != "":
		if !artifactIDRe.MatchString(req.ArtifactID) || !sha256Re.MatchString(req.SHA256) {
			return osengine.Source{}, localrpc.Errorf(localrpc.CodeBadRequest, "artifact_id and a lower-case sha256 are required")
		}
		path := filepath.Join(h.ArtifactsDir, req.ArtifactID)
		st, err := os.Lstat(path)
		if err != nil || !st.Mode().IsRegular() {
			return osengine.Source{}, localrpc.Errorf(localrpc.CodeBadRequest, "artifact %s is not a downloaded file", req.ArtifactID)
		}
		return osengine.Source{File: path, SHA256: req.SHA256}, nil
	case req.OCIRef != "":
		if !osengine.ValidOCIRef(req.OCIRef) {
			return osengine.Source{}, localrpc.Errorf(localrpc.CodeBadRequest, "oci_ref must be registry/repository@sha256:digest")
		}
		return osengine.Source{OCIRef: req.OCIRef, Username: req.Username, Password: req.Password}, nil
	}
	return osengine.Source{}, localrpc.Errorf(localrpc.CodeBadRequest, "os.install needs artifact_id or oci_ref")
}

// parseOSResponse finds the engine's JSON answer: the last line that is a JSON
// object (systemd-run --pipe mixes the engine's log lines in).
func parseOSResponse(out []byte) (osengine.Response, error) {
	lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
	for i := len(lines) - 1; i >= 0; i-- {
		line := bytes.TrimSpace(lines[i])
		if len(line) == 0 || line[0] != '{' {
			continue
		}
		var r osengine.Response
		if err := json.Unmarshal(line, &r); err == nil {
			return r, nil
		}
	}
	return osengine.Response{}, fmt.Errorf("the OS engine gave no answer: %s", firstLine(string(out)))
}
