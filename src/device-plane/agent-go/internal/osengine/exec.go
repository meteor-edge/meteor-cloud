package osengine

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
)

// Operations of `meteorcli os exec` (and the helper's os.* operations).
const (
	OpState    = "state"
	OpInstall  = "install"
	OpCommit   = "commit"
	OpRollback = "rollback"
)

// Request is what `meteorcli os exec` reads on stdin. Secrets (registry
// passwords) travel only here.
type Request struct {
	Op     string `json:"op"`
	Source Source `json:"source"`
}

// Response is the one JSON line `meteorcli os exec` prints last.
type Response struct {
	OK bool `json:"ok"`
	// State is the system after the operation (always tried, also after a failure).
	State *State `json:"state,omitempty"`
	// AutoCommit: commit was asked of an engine that commits by itself.
	AutoCommit bool   `json:"auto_commit,omitempty"`
	Error      string `json:"error,omitempty"`
}

// Exec runs one operation as root. It re-checks a file source (regular file,
// not a link, SHA-256 matches) right before the engine reads it.
func Exec(ctx context.Context, env Env, req Request) Response {
	eng, err := New(env)
	if err != nil {
		return Response{Error: err.Error()}
	}
	var opErr error
	resp := Response{}
	switch req.Op {
	case OpState:
	case OpInstall:
		if opErr = checkSource(eng.Caps(), req.Source); opErr == nil {
			opErr = eng.Install(ctx, req.Source)
		}
	case OpCommit:
		opErr = eng.Commit(ctx)
		if errors.Is(opErr, ErrAutoCommit) {
			resp.AutoCommit, opErr = true, nil
		}
	case OpRollback:
		opErr = eng.Rollback(ctx)
	default:
		return Response{Error: fmt.Sprintf("unknown operation %q", req.Op)}
	}
	st, stErr := eng.State(ctx)
	if stErr == nil {
		resp.State = &st
	}
	switch {
	case opErr != nil:
		resp.Error = opErr.Error()
	case stErr != nil:
		resp.Error = stErr.Error()
	default:
		resp.OK = true
	}
	return resp
}

// checkSource refuses a source the engine does not take, and a file that is
// not what the signed release says.
func checkSource(caps Caps, src Source) error {
	kind := src.Kind()
	supported := false
	for _, s := range caps.Sources {
		supported = supported || s == kind
	}
	if !supported {
		return fmt.Errorf("this OS engine does not install from %s sources", kind)
	}
	if kind == SourceOCI {
		if !ValidOCIRef(src.OCIRef) {
			return fmt.Errorf("%q is not registry/repository@sha256:digest", src.OCIRef)
		}
		return nil
	}
	return VerifyFile(src.File, src.SHA256)
}

// VerifyFile checks that path is a regular file (not a symlink) whose SHA-256
// is want.
func VerifyFile(path, want string) error {
	want = strings.ToLower(want)
	if len(want) != 64 {
		return errors.New("a file source needs its sha256")
	}
	st, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("OS image: %w", err)
	}
	if !st.Mode().IsRegular() {
		return fmt.Errorf("OS image %s is not a regular file", path)
	}
	f, err := os.OpenFile(path, os.O_RDONLY, 0)
	if err != nil {
		return fmt.Errorf("OS image: %w", err)
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return fmt.Errorf("OS image: %w", err)
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != want {
		return fmt.Errorf("OS image %s does not match the signed checksum", path)
	}
	return nil
}
