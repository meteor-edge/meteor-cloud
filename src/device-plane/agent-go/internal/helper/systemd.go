package helper

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"

	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/localrpc"
)

// maxUnitBytes matches the Python meteorcli-systemd helper.
const maxUnitBytes = 256 << 10

// InstallUnitRequest is the params of systemd.install_unit. A systemd deploy is
// root-equivalent by design (as Docker is): the helper checks the name and the
// shape of the file, not what ExecStart runs. The agent only asks for units
// from a verified release.
type InstallUnitRequest struct {
	// Name is the unit file name, e.g. "demo-app.service".
	Name string `json:"name"`
	// Content is the unit file.
	Content string `json:"content"`
	// NoStart installs and enables without (re)starting.
	NoStart bool `json:"no_start"`
}

// InstallUnitReply is the answer of systemd.install_unit.
type InstallUnitReply struct {
	Installed string `json:"installed"`
	Started   bool   `json:"started"`
}

func (r *InstallUnitRequest) validate() error {
	bad := func(format string, args ...any) error {
		return localrpc.Errorf(localrpc.CodeBadRequest, format, args...)
	}
	if err := checkUnitName(r.Name); err != nil {
		return err
	}
	switch {
	case len(r.Content) > maxUnitBytes:
		return bad("unit file is larger than %d bytes", maxUnitBytes)
	case !utf8.ValidString(r.Content) || strings.ContainsRune(r.Content, 0):
		return bad("unit file must be UTF-8 text")
	case !strings.Contains(r.Content, "[Service]"):
		return bad("unit file must contain a [Service] section")
	}
	return nil
}

// checkUnitName accepts a .service name the deploy module may install.
func checkUnitName(name string) error {
	if !validName.MatchString(name) || !strings.HasSuffix(name, ".service") || name == ".service" {
		return badRequest("name must be a .service file name of a-z, 0-9, '.', '_' or '-'")
	}
	if strings.HasPrefix(name, "meteorcli") {
		return badRequest("meteorcli units cannot be changed through the helper")
	}
	return nil
}

// auditInstallUnit logs the unit name; the content may hold secrets.
func auditInstallUnit(raw json.RawMessage) []any {
	var r InstallUnitRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"unit", r.Name, "no_start", r.NoStart}
}

func (h Host) installUnit(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var req InstallUnitRequest
	if err := decode(raw, &req); err != nil {
		return nil, err
	}
	if err := req.validate(); err != nil {
		return nil, err
	}
	reply, err := h.applyUnit(ctx, req)
	if err != nil {
		return nil, err
	}
	// A plain unit runs nothing from a bundle: the files of an earlier bundle
	// version go (a rollback to it unpacks them again).
	if err := h.removeAppDir(req.Name); err != nil {
		return nil, err
	}
	return reply, nil
}

// applyUnit writes a checked unit, records it, and enables and (unless
// NoStart) restarts it.
func (h Host) applyUnit(ctx context.Context, req InstallUnitRequest) (InstallUnitReply, error) {
	dest := filepath.Join(h.UnitDir, req.Name)
	if st, err := os.Lstat(dest); err == nil && st.Mode()&fs.ModeSymlink != 0 {
		return InstallUnitReply{}, localrpc.Errorf(localrpc.CodeBadRequest, "%s is a symlink", dest)
	} else if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return InstallUnitReply{}, err
	}
	if err := os.MkdirAll(h.UnitDir, 0o755); err != nil {
		return InstallUnitReply{}, err
	}
	// The temp file does not end in .service, so systemd ignores a leftover.
	if err := config.WriteFileAtomic(dest, bytes.Clone([]byte(req.Content)), 0o644); err != nil {
		return InstallUnitReply{}, err
	}
	if err := h.recordUnit(req.Name); err != nil {
		return InstallUnitReply{}, err
	}
	steps := [][]string{{"daemon-reload"}, {"enable", "--", req.Name}}
	if !req.NoStart {
		steps = append(steps, []string{"restart", "--", req.Name})
	}
	for _, args := range steps {
		if _, err := h.Run(ctx, "systemctl", args...); err != nil {
			return InstallUnitReply{}, err
		}
	}
	return InstallUnitReply{Installed: req.Name, Started: !req.NoStart}, nil
}

// SystemdControlRequest is the params of systemd.control: act on a unit the
// deploy module installed. meteorcli units are refused.
type SystemdControlRequest struct {
	Unit string `json:"unit"`
	// Action is is_active, restart or remove (disable, stop, delete the unit file).
	Action string `json:"action"`
}

// SystemdControlReply is the answer of systemd.control. Active is set by is_active.
type SystemdControlReply struct {
	Active bool `json:"active"`
}

func auditSystemdControl(raw json.RawMessage) []any {
	var r SystemdControlRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"unit", r.Unit, "action", r.Action}
}

func (h Host) systemdControl(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var req SystemdControlRequest
	if err := decode(raw, &req); err != nil {
		return nil, err
	}
	if !validName.MatchString(req.Unit) || !strings.HasSuffix(req.Unit, ".service") {
		return nil, localrpc.Errorf(localrpc.CodeBadRequest, "unit must be a .service name of a-z, 0-9, '.', '_' or '-'")
	}
	if strings.HasPrefix(req.Unit, "meteorcli") {
		return nil, localrpc.Errorf(localrpc.CodeBadRequest, "meteorcli units cannot be changed through the helper")
	}
	switch req.Action {
	case "is_active":
		// Any non-zero exit (inactive, failed, unknown unit) is "not active".
		_, err := h.Run(ctx, "systemctl", "is-active", "--quiet", "--", req.Unit)
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return SystemdControlReply{Active: err == nil}, nil
	case "restart":
		_, err := h.Run(ctx, "systemctl", "restart", "--", req.Unit)
		return SystemdControlReply{}, err
	case "remove":
		return SystemdControlReply{}, h.removeUnit(ctx, req.Unit, false)
	}
	return nil, localrpc.Errorf(localrpc.CodeBadRequest, "action must be is_active, restart or remove")
}

// nothingToClean is how systemctl clean reports a unit without directories
// to clean (org.freedesktop.systemd1.NothingToClean).
const nothingToClean = "No matching resources found"

// removeUnit stops, disables and deletes a unit file and the files of its
// bundle, and forgets it. deleteData also removes the directories systemd
// keeps for the unit (StateDirectory=, CacheDirectory=, LogsDirectory=, ...).
func (h Host) removeUnit(ctx context.Context, unit string, deleteData bool) error {
	dest := filepath.Join(h.UnitDir, unit)
	st, statErr := os.Lstat(dest)
	installed := statErr == nil && st.Mode().IsRegular()
	if _, err := h.Run(ctx, "systemctl", "disable", "--now", "--", unit); err != nil && installed {
		// The unit may still run (RefuseManualStop=, say): keep its file
		// so it can be stopped and removed later. A unit we never
		// installed failing to disable is fine.
		return err
	}
	if installed && deleteData {
		// Only while the unit is still loaded: systemd reads the directories
		// from it. It is stopped, as clean requires.
		// A unit without such directories has nothing to clean: systemd
		// says "No matching resources found." and fails, which is fine.
		if _, err := h.Run(ctx, "systemctl", "clean", "--what=all", "--", unit); err != nil &&
			!strings.Contains(err.Error(), nothingToClean) {
			return err
		}
	}
	if err := h.removeAppDir(unit); err != nil {
		return err
	}
	if installed {
		if err := os.Remove(dest); err != nil {
			return err
		}
	}
	if err := h.forgetUnit(unit); err != nil {
		return err
	}
	_, err := h.Run(ctx, "systemctl", "daemon-reload")
	return err
}
