package osengine

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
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
	// StateError: the operation worked, but reading the state afterwards did
	// not (State is then nil). Only for OpState is that a failure.
	StateError string `json:"state_error,omitempty"`
}

// Exec runs one operation as root. A file source (a regular file, not a
// link) is copied into the root-only staging directory while it is hashed;
// the engine installs that copy, which matches the signed SHA-256 and which
// nobody else can change, and the copy is removed afterwards.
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
		var staged string
		if staged, opErr = checkSource(eng.Caps(), req.Source, stagingDir(env)); opErr == nil {
			src := req.Source
			if staged != "" {
				defer os.Remove(staged)
				src.File = staged
			}
			opErr = eng.Install(ctx, src)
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
	case stErr != nil && req.Op == OpState:
		resp.Error = stErr.Error()
	default:
		// The operation's own result: an install that armed the new slot
		// worked even when the state cannot be read right after it.
		resp.OK = true
		if stErr != nil {
			resp.StateError = stErr.Error()
		}
	}
	return resp
}

func stagingDir(env Env) string {
	if env.StagingDir != "" {
		return env.StagingDir
	}
	return filepath.Join(env.Root, DefaultStagingDir)
}

// checkSource refuses a source the engine does not take, and a file that is
// not what the signed release says. For a file it returns the path of the
// verified private copy (the caller removes it).
func checkSource(caps Caps, src Source, staging string) (string, error) {
	kind := src.Kind()
	supported := false
	for _, s := range caps.Sources {
		supported = supported || s == kind
	}
	if !supported {
		return "", fmt.Errorf("this OS engine does not install from %s sources", kind)
	}
	if kind == SourceOCI {
		if !ValidOCIRef(src.OCIRef) {
			return "", fmt.Errorf("%q is not registry/repository@sha256:digest", src.OCIRef)
		}
		return "", nil
	}
	return StageVerified(src.File, src.SHA256, staging)
}

// StageVerified copies path, which must be a regular file (a link, a FIFO or
// a device is refused without blocking), into dir (made root-only) while
// hashing it, and returns the copy when its SHA-256 is want. The copy is what
// the engine reads: writes to path after this cannot change it.
func StageVerified(path, want, dir string) (string, error) {
	want = strings.ToLower(want)
	if len(want) != 64 {
		return "", errors.New("a file source needs its sha256")
	}
	in, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, syscall.ELOOP) {
			return "", fmt.Errorf("OS image %s is not a regular file (a link)", path)
		}
		return "", fmt.Errorf("OS image: %w", err)
	}
	defer in.Close()
	if st, err := in.Stat(); err != nil || !st.Mode().IsRegular() {
		return "", fmt.Errorf("OS image %s is not a regular file", path)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", fmt.Errorf("OS image staging: %w", err)
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		return "", fmt.Errorf("OS image staging: %w", err)
	}
	out, err := os.CreateTemp(dir, "image-*.mender")
	if err != nil {
		return "", fmt.Errorf("OS image staging: %w", err)
	}
	staged := out.Name()
	fail := func(err error) (string, error) {
		out.Close()
		os.Remove(staged)
		return "", err
	}
	h := sha256.New()
	if _, err := io.Copy(io.MultiWriter(out, h), in); err != nil {
		return fail(fmt.Errorf("OS image staging: %w", err))
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != want {
		return fail(fmt.Errorf("OS image %s does not match the signed checksum", path))
	}
	if err := errors.Join(out.Sync(), out.Close()); err != nil {
		os.Remove(staged)
		return "", fmt.Errorf("OS image staging: %w", err)
	}
	return staged, nil
}
