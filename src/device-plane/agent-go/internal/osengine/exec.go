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

// Exec runs one operation as root. A file source (a regular file, not a
// link) is made root-owned and read-only, hashed, and handed to the engine as
// the very open file that was hashed (by /proc path).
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
// not what the signed release says. For a file it returns it open, locked
// and verified (see LockVerified); the caller closes it.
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
	return LockVerified(src.File, src.SHA256)
}

// LockVerified opens path, which must be a regular file (a link, a FIFO or a
// device is refused without blocking), makes that file root-owned and
// read-only through the open descriptor, checks that no process still has it
// open for writing, then hashes it and returns it at offset 0 when its
// SHA-256 is want. The engine reads this descriptor: a rename of another file
// into place changes nothing, once the file is locked the agent's account can
// no longer open it for writing, and a writer that opened it before is
// refused. No copy is made, so an OS update needs no more space than the
// image itself.
func LockVerified(path, want string) (*os.File, error) {
	want = strings.ToLower(want)
	if len(want) != 64 {
		return nil, errors.New("a file source needs its sha256")
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, syscall.ELOOP) {
			return nil, fmt.Errorf("OS image %s is not a regular file (a link)", path)
		}
		return nil, fmt.Errorf("OS image: %w", err)
	}
	fail := func(err error) (*os.File, error) {
		f.Close()
		return nil, err
	}
	if st, err := f.Stat(); err != nil || !st.Mode().IsRegular() {
		return fail(fmt.Errorf("OS image %s is not a regular file", path))
	}
	if os.Geteuid() == 0 {
		if err := f.Chown(0, 0); err != nil {
			return fail(fmt.Errorf("OS image: %w", err))
		}
	}
	if err := f.Chmod(0o444); err != nil {
		return fail(fmt.Errorf("OS image: %w", err))
	}
	if err := noWriters(f); err != nil {
		return fail(fmt.Errorf("OS image %s: %w", path, err))
	}
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return fail(fmt.Errorf("OS image: %w", err))
	}
	if got := hex.EncodeToString(h.Sum(nil)); got != want {
		return fail(fmt.Errorf("OS image %s does not match the signed checksum", path))
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return fail(fmt.Errorf("OS image: %w", err))
	}
	return f, nil
}

// noWriters fails when any process has f's file open for writing: the kernel
// grants a read lease only then (fcntl F_SETLEASE). The lease is let go at
// once; the file is already read-only and root-owned, so no new writer can
// open it. A file system without leases is not checked.
func noWriters(f *os.File) error {
	fd := f.Fd()
	_, _, errno := syscall.Syscall(syscall.SYS_FCNTL, fd, syscall.F_SETLEASE, syscall.F_RDLCK)
	switch errno {
	case 0:
		_, _, _ = syscall.Syscall(syscall.SYS_FCNTL, fd, syscall.F_SETLEASE, syscall.F_UNLCK)
		return nil
	case syscall.EAGAIN, syscall.EBUSY:
		return errors.New("another process still has the file open for writing")
	}
	return nil
}
