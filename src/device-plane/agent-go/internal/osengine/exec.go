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

// Exec runs one operation as root. It re-checks a file source (regular file,
// not a link, SHA-256 matches) right before the engine reads it, and hands
// the engine the very file it hashed (an open descriptor, by /proc path), so
// renaming another file into place after the check changes nothing.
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
		var f *os.File
		if f, opErr = checkSource(eng.Caps(), req.Source); opErr == nil {
			src := req.Source
			if f != nil {
				defer f.Close()
				src.File = fmt.Sprintf("/proc/%d/fd/%d", os.Getpid(), f.Fd())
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

// checkSource refuses a source the engine does not take, and a file that is
// not what the signed release says. For a file it returns the open, verified
// file (the caller closes it).
func checkSource(caps Caps, src Source) (*os.File, error) {
	kind := src.Kind()
	supported := false
	for _, s := range caps.Sources {
		supported = supported || s == kind
	}
	if !supported {
		return nil, fmt.Errorf("this OS engine does not install from %s sources", kind)
	}
	if kind == SourceOCI {
		if !ValidOCIRef(src.OCIRef) {
			return nil, fmt.Errorf("%q is not registry/repository@sha256:digest", src.OCIRef)
		}
		return nil, nil
	}
	return OpenVerified(src.File, src.SHA256)
}

// OpenVerified opens path, which must be a regular file (a symlink is
// refused, also one swapped in during the check), and checks that its SHA-256
// is want. It returns the file rewound to its start.
func OpenVerified(path, want string) (*os.File, error) {
	want = strings.ToLower(want)
	if len(want) != 64 {
		return nil, errors.New("a file source needs its sha256")
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		if errors.Is(err, syscall.ELOOP) {
			return nil, fmt.Errorf("OS image %s is not a regular file (a link)", path)
		}
		return nil, fmt.Errorf("OS image: %w", err)
	}
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() {
		f.Close()
		return nil, fmt.Errorf("OS image %s is not a regular file", path)
	}
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		f.Close()
		return nil, fmt.Errorf("OS image: %w", err)
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != want {
		f.Close()
		return nil, fmt.Errorf("OS image %s does not match the signed checksum", path)
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		f.Close()
		return nil, fmt.Errorf("OS image: %w", err)
	}
	return f, nil
}
