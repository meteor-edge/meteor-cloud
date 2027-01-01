package helper

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"meteorcloud/meteorcli/internal/localrpc"
)

// projectRe is a Compose project name (Compose allows no dots or capitals).
var projectRe = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,62}$`)

// ComposeRequest is the params of the compose.* operations. Files must be in
// the project's own directory under the agent's compose directory, where the
// deploy module writes only verified artifacts.
type ComposeRequest struct {
	Project string `json:"project"`
	// File is the compose file (compose.services, compose.up).
	File string `json:"file,omitempty"`
	// EnvFile feeds ${VAR} substitution (optional).
	EnvFile string `json:"env_file,omitempty"`
	// OverrideFile adds the MeteorCloud env and token mount to every service (compose.up).
	OverrideFile string `json:"override_file,omitempty"`
	// ForceRecreate recreates containers although nothing changed (compose.up).
	ForceRecreate bool `json:"force_recreate,omitempty"`
	// LocalBus creates the shared local network first, if it is missing (compose.up).
	LocalBus bool `json:"local_bus,omitempty"`
}

// LocalBusNetwork is the Docker network MeteorHub apps share on a device
// (deploy feature "local_bus"). It is internal: nothing on it is reachable
// from outside the device, and it gives no way out either. Apps that need
// the LAN or the internet keep their own project network as well.
const LocalBusNetwork = "meteor-local"

// ensureLocalBus creates the local bus network once. Its name is fixed, so a
// release cannot create or join any other network through this. A network of
// that name that is not internal, or was not made by the agent, is refused:
// joining it would give the bus apps a way out.
func (h Host) ensureLocalBus(ctx context.Context) error {
	switch h.localBusState(ctx) {
	case localBusOK:
		return nil
	case localBusForeign:
		return errLocalBusForeign
	}
	out, err := h.engineRun(ctx, "network", "create", "--internal", "--label", localBusLabel+"=1", LocalBusNetwork)
	if err != nil {
		// Two deploys at once: the other one created it.
		switch h.localBusState(ctx) {
		case localBusOK:
			return nil
		case localBusForeign:
			return errLocalBusForeign
		}
		return fmt.Errorf("could not create the local network %s: %s", LocalBusNetwork, strings.TrimSpace(string(out)))
	}
	return nil
}

const localBusLabel = "io.meteorcloud.local-bus"

var errLocalBusForeign = fmt.Errorf("a Docker network named %s exists but is not the agent's internal network; "+
	"remove it (docker network rm %s) and deploy again", LocalBusNetwork, LocalBusNetwork)

type localBus int

const (
	localBusMissing localBus = iota
	localBusOK
	localBusForeign
)

func (h Host) localBusState(ctx context.Context) localBus {
	out, err := h.engineRun(ctx, "network", "inspect", "--format",
		`{{.Internal}} {{index .Labels "`+localBusLabel+`"}}`, LocalBusNetwork)
	if err != nil {
		return localBusMissing
	}
	if strings.TrimSpace(string(out)) == "true 1" {
		return localBusOK
	}
	return localBusForeign
}

func auditCompose(raw json.RawMessage) []any {
	var r ComposeRequest
	_ = json.Unmarshal(raw, &r)
	return []any{"project", r.Project}
}

// base returns `compose -p P -f F [--env-file E]`, checking every path.
func (r *ComposeRequest) base(h Host, needFile bool) ([]string, error) {
	if !projectRe.MatchString(r.Project) {
		return nil, badRequest("%q is not a compose project name", r.Project)
	}
	args := []string{"compose", "-p", r.Project}
	if !needFile {
		return args, nil
	}
	dir := filepath.Join(h.ComposeDir, r.Project)
	file, err := within(dir, r.File, 1)
	if err != nil {
		return nil, err
	}
	args = append(args, "-f", file)
	if r.EnvFile != "" {
		env, err := within(dir, r.EnvFile, 1)
		if err != nil {
			return nil, err
		}
		args = append(args, "--env-file", env)
	}
	return args, nil
}

func (h Host) composeServices(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r ComposeRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	args, err := r.base(h, true)
	if err != nil {
		return nil, err
	}
	return h.dockerStdout(ctx, append(args, "config", "--services")...)
}

func (h Host) composeUp(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r ComposeRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	args, err := r.base(h, true)
	if err != nil {
		return nil, err
	}
	if r.OverrideFile != "" {
		override, err := within(filepath.Join(h.ComposeDir, r.Project), r.OverrideFile, 1)
		if err != nil {
			return nil, err
		}
		args = append(args, "-f", override)
	}
	if r.LocalBus {
		if err := h.ensureLocalBus(ctx); err != nil {
			return DockerOutput{Output: err.Error(), OK: false}, nil
		}
	}
	logs, err := h.composeLogCaps(ctx, args)
	if err != nil {
		return nil, err
	}
	if logs != "" {
		defer os.Remove(logs)
		args = append(args, "-f", logs)
	}
	args = append(args, "up", "-d", "--remove-orphans")
	if r.ForceRecreate {
		args = append(args, "--force-recreate")
	}
	return h.dockerRun(ctx, args...)
}

func (h Host) composePS(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r ComposeRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	args, err := r.base(h, false)
	if err != nil {
		return nil, err
	}
	return h.dockerStdout(ctx, append(args, "ps", "-a", "--format", "json")...)
}

func (h Host) composeDown(ctx context.Context, _ localrpc.Peer, raw json.RawMessage) (any, error) {
	var r ComposeRequest
	if err := decode(raw, &r); err != nil {
		return nil, err
	}
	args, err := r.base(h, false)
	if err != nil {
		return nil, err
	}
	return h.dockerRun(ctx, append(args, "down", "--remove-orphans")...)
}
