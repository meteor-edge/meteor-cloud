// Package osengine is the device side of A/B OS updates: one small adapter per
// OS engine (Mender, Kairos) behind the Engine interface. An engine only
// writes the inactive slot, arms the bootloader, and commits or rolls back.
// Everything else (when to install, the health gate after the reboot,
// reporting) belongs to MeteorCloud and the agent (internal/osupdate).
//
// The engine is a property of the flashed image: /usr/lib/meteorcli/os-image.json
// names it. Engines run as root inside a transient systemd unit that the root
// helper starts (helper os.* operations run `meteorcli os exec`); the agent
// never runs them itself. See docs/fleet/os-updates.md.
package osengine

import (
	"context"
	"errors"
	"fmt"
	"sort"
	"time"
)

// Engine names (os-image.json "engine", release spec "engine").
const (
	Mender = "mender"
	Kairos = "kairos"
)

// Source kinds an engine installs from (Caps.Sources).
const (
	SourceFile = "file" // a local file the agent downloaded and the helper re-hashed
	SourceOCI  = "oci"  // an OCI image, pinned by digest, that the engine pulls
)

// ErrAutoCommit is what Commit returns for an engine that has no explicit
// commit (Kairos): a boot that came up is already permanent.
var ErrAutoCommit = errors.New("this OS engine commits by itself")

// Caps says how an engine behaves; the agent's state machine adapts to it.
type Caps struct {
	// ExplicitCommit: a trial boot stays a trial until Commit (Mender). Without
	// it (Kairos) a boot that reaches userspace is kept.
	ExplicitCommit bool `json:"explicit_commit"`
	// PersistentRollback: Rollback returns to the previous OS for good (Mender).
	// Without it (Kairos) it lasts one boot, and the agent re-installs the
	// previous image to make it stick.
	PersistentRollback bool `json:"persistent_rollback"`
	// Sources are the Source kinds Install takes.
	Sources []string `json:"sources"`
}

// State is what the engine reports about the running system.
type State struct {
	Engine        string `json:"engine"`
	EngineVersion string `json:"engine_version,omitempty"`
	// DeviceType is the engine's board name (Mender device_type), "" if none.
	DeviceType string `json:"device_type,omitempty"`
	// Booted is the running OS release (Mender artifact name; os-image.json
	// artifact_name otherwise).
	Booted string `json:"booted"`
	// ActiveSlot is the slot or boot entry running now ("2"/"3" for Mender's
	// root partition number, active/passive/recovery for Kairos).
	ActiveSlot string `json:"active_slot,omitempty"`
	// Pending: a trial boot is waiting for Commit (or a staged install waits
	// for a reboot).
	Pending bool `json:"pending"`
	// Staged is the image an install wrote in this boot, waiting for the
	// reboot, when the engine keeps no pending flag for it (Kairos: its OCI
	// ref); "" when none.
	Staged string `json:"staged,omitempty"`
	Caps   Caps   `json:"caps"`
}

// Source is what to install.
type Source struct {
	// File is a local image (SourceFile); SHA256 its checksum, checked by the helper.
	File   string `json:"file,omitempty"`
	SHA256 string `json:"sha256,omitempty"`
	// OCIRef is registry/repository@sha256:digest (SourceOCI).
	OCIRef string `json:"oci_ref,omitempty"`
	// Registry credentials for OCIRef (a short-lived pull password). Secret:
	// they reach the engine on stdin and a private file, never a command line.
	Username string `json:"username,omitempty"`
	Password string `json:"password,omitempty"`
}

// Kind is the Source kind of s.
func (s Source) Kind() string {
	if s.OCIRef != "" {
		return SourceOCI
	}
	return SourceFile
}

// Runner runs a tool with an argument list (never a shell) and extra
// environment, and returns its combined output.
type Runner func(ctx context.Context, env []string, name string, args ...string) ([]byte, error)

// ErrTruncated wraps a Runner error for a tool that succeeded but printed more
// than the runner keeps: its output cannot be parsed, but what it did stands.
var ErrTruncated = errors.New("tool output truncated")

// act runs a tool for what it does, not for what it prints: a successful run
// whose output was cut short still succeeded.
func (e Env) act(ctx context.Context, env []string, name string, args ...string) error {
	if _, err := e.Run(ctx, env, name, args...); err != nil && !errors.Is(err, ErrTruncated) {
		return err
	}
	return nil
}

// Env is what an engine adapter works with.
type Env struct {
	// Root prefixes every file read ("" on a device; a scratch tree in tests).
	Root string
	// Run executes the engine's tools.
	Run Runner
	// Image is the flashed image's description.
	Image Image
	// TempDir is where private files (registry credentials) go ("" for os.TempDir).
	TempDir string
}

// InstallTimeout bounds one install (writing a whole root slot to an SD card
// takes minutes); ShortTimeout bounds the other operations. The helper runs
// the engine for at most this long, and the agent waits that long for it.
const (
	InstallTimeout = 75 * time.Minute
	ShortTimeout   = 5 * time.Minute
)

// Engine is the lowest common denominator of Mender and Kairos.
type Engine interface {
	Name() string
	Caps() Caps
	// State reads the running system.
	State(ctx context.Context) (State, error)
	// Install writes the inactive slot and arms the bootloader for one trial
	// boot (Mender) or for the next boots (Kairos). The caller reboots.
	Install(ctx context.Context, src Source) error
	// Commit makes the trial boot permanent; ErrAutoCommit when there is none.
	Commit(ctx context.Context) error
	// Rollback arms the previous OS for the next boot; the caller reboots.
	Rollback(ctx context.Context) error
}

// factories lists the engines. Add one: a file with an adapter and one line here.
var factories = map[string]func(Env) Engine{
	Mender: func(e Env) Engine { return &mender{env: e} },
	Kairos: func(e Env) Engine { return &kairos{env: e} },
}

// Names returns the known engines, sorted.
func Names() []string {
	out := make([]string, 0, len(factories))
	for n := range factories {
		out = append(out, n)
	}
	sort.Strings(out)
	return out
}

// Known reports whether name is an engine this agent has an adapter for.
func Known(name string) bool { _, ok := factories[name]; return ok }

// New returns the adapter for env.Image.Engine.
func New(env Env) (Engine, error) {
	f, ok := factories[env.Image.Engine]
	if !ok {
		return nil, fmt.Errorf("unknown OS engine %q", env.Image.Engine)
	}
	return f(env), nil
}
