package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"strings"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/osupdate"
	"meteorcloud/meteorcli/internal/state"
)

// osToolPath is the only PATH the OS engine's tools run with.
const osToolPath = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

// runOS is `meteorcli os`: A/B OS updates (docs/fleet/os-updates.md).
//
//	meteorcli os status                 what runs, and the update in progress
//	meteorcli os exec                   (root) one engine operation; the helper runs it
//	meteorcli os guard [--expire ...]   (root) the boot-time safety net
func runOS(ctx context.Context, env *Env, args []string) int {
	if len(args) == 0 {
		fmt.Fprintln(env.Stderr, "usage: meteorcli os status | exec | guard [--expire --release ID]")
		return 2
	}
	switch args[0] {
	case "status":
		return osStatus(env)
	case "exec":
		return osExec(ctx, env, os.Stdin)
	case "guard":
		return osGuard(ctx, env, args[1:])
	}
	fmt.Fprintf(env.Stderr, "unknown 'os' command %q\n", args[0])
	return 2
}

func osStatus(env *Env) int {
	img, err := osengine.LoadImage(env.Paths.Root)
	if errors.Is(err, osengine.ErrNoImage) {
		fmt.Fprintln(env.Stdout, "This is not an A/B device: OS releases do not apply (app deploys do).")
		return 0
	}
	if err != nil {
		fmt.Fprintln(env.Stderr, "error:", err)
		return 1
	}
	fmt.Fprintf(env.Stdout, "OS engine:   %s\nImage:       %s %s\n", img.Engine, img.ArtifactName, img.Version)
	st, err := state.NewStore(env.Paths.StateDir)
	if err != nil {
		return 0
	}
	if s, ok := osupdate.CurrentStatus(env.Paths.Root, st); ok {
		fmt.Fprintf(env.Stdout, "Running:     %s (slot %s, engine %s)\n", s.Booted, orDash(s.Slot), orDash(s.Version))
		if s.Pending {
			fmt.Fprintln(env.Stdout, "Pending:     an installed OS waits for its commit")
		}
	} else {
		fmt.Fprintln(env.Stdout, "Running:     - (the agent has not read the OS engine in this boot yet)")
	}
	if r, err := osupdate.LoadRecord(st); err == nil && r.Phase != osupdate.PhaseIdle {
		fmt.Fprintf(env.Stdout, "Last update: %s -> %s: %s\n", orDash(r.From), r.Target, r.Phase)
		if r.LastError != "" {
			fmt.Fprintf(env.Stdout, "             %s\n", r.LastError)
		}
	}
	fmt.Fprintf(env.Stdout, "Root:        %s\n", orDash(osupdate.RootMode(env.Paths.Root)))
	return 0
}

// osExec runs one engine operation as root: the helper's os.* operations
// start it with systemd-run and read the JSON line it prints last.
func osExec(ctx context.Context, env *Env, stdin io.Reader) int {
	out := json.NewEncoder(env.Stdout)
	answer := func(r osengine.Response) int {
		_ = out.Encode(r)
		return 0
	}
	if os.Geteuid() != 0 && env.Paths.Root == "" {
		return answer(osengine.Response{Error: "meteorcli os exec must run as root (the helper starts it)"})
	}
	var req osengine.Request
	dec := json.NewDecoder(io.LimitReader(stdin, 1<<16))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&req); err != nil {
		return answer(osengine.Response{Error: "request: " + err.Error()})
	}
	img, err := osengine.LoadImage(env.Paths.Root)
	if err != nil {
		return answer(osengine.Response{Error: err.Error()})
	}
	return answer(osengine.Exec(ctx, osengine.Env{Root: env.Paths.Root, Run: runOSTool(env.Stderr), Image: img}, req))
}

// osLogLimit bounds how much tool output one `meteorcli os exec` copies to
// stderr. The helper reads stderr and the final JSON answer from one pipe and
// keeps at most 1 MiB, so the logs must never crowd the answer out.
const osLogLimit = 256 << 10

// cappedLog writes the first max bytes to w, then one note, then nothing.
type cappedLog struct {
	w         io.Writer
	max, n    int
	truncated bool
}

func (c *cappedLog) Write(p []byte) (int, error) {
	if room := c.max - c.n; room > 0 {
		chunk := p
		if len(chunk) > room {
			chunk = chunk[:room]
		}
		k, _ := c.w.Write(chunk)
		c.n += k
	} else if !c.truncated {
		c.truncated = true
		fmt.Fprintln(c.w, "\n[meteorcli: further engine output is not shown here]")
	}
	return len(p), nil
}

// lookOSTool finds name in the fixed root-owned osToolPath only: the
// inherited PATH is never searched.
func lookOSTool(name string) (string, error) {
	if name == "" || strings.ContainsRune(name, '/') {
		return "", fmt.Errorf("%q is not a tool name", name)
	}
	for _, dir := range strings.Split(osToolPath, ":") {
		path := dir + "/" + name
		if st, err := os.Stat(path); err == nil && st.Mode().IsRegular() && st.Mode()&0o111 != 0 {
			return path, nil
		}
	}
	return "", fmt.Errorf("%s not found in %s", name, osToolPath)
}

// runOSTool runs an engine tool from the safe PATH; its output also goes to
// stderr (bounded), so the journal of the transient unit shows it.
func runOSTool(log io.Writer) osengine.Runner {
	logged := &cappedLog{w: log, max: osLogLimit}
	return func(ctx context.Context, extra []string, name string, args ...string) ([]byte, error) {
		path, err := lookOSTool(name)
		if err != nil {
			return nil, err
		}
		cmd := exec.CommandContext(ctx, path, args...)
		cmd.Env = append([]string{"PATH=" + osToolPath, "LANG=C.UTF-8"}, extra...)
		var buf bytes.Buffer
		// One writer for both streams: os/exec then copies them in one goroutine.
		w := io.MultiWriter(&buf, logged)
		cmd.Stdout, cmd.Stderr = w, w
		if err := cmd.Run(); err != nil {
			return buf.Bytes(), fmt.Errorf("%s: %w: %s", name, err, lastLines(buf.String(), 3))
		}
		return buf.Bytes(), nil
	}
}

func lastLines(s string, n int) string {
	lines := strings.Split(strings.TrimSpace(s), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, " / ")
}

// osGuard arms (at boot) or fires (from its timer) the rollback of an OS
// update the agent never confirmed.
func osGuard(ctx context.Context, env *Env, args []string) int {
	fl := newFlags(env, "os guard", "[--expire --release ID]")
	expire := fl.Bool("expire", false, "The timer fired: roll back if the update still waits.")
	release := fl.String("release", "", "The release the timer was armed for.")
	if code, done := parseFlags(fl, args); done {
		return code
	}
	log := agent.NewLogger(env.Stderr, slog.LevelInfo).With("module", "os-guard")
	if os.Geteuid() != 0 && env.Paths.Root == "" {
		log.Error("meteorcli os guard must run as root")
		return 1
	}
	img, err := osengine.LoadImage(env.Paths.Root)
	if errors.Is(err, osengine.ErrNoImage) {
		return 0 // a stock device: nothing to guard
	}
	if err != nil {
		log.Error("read the OS image file", "err", err)
		return 1
	}
	eng, err := osengine.New(osengine.Env{Root: env.Paths.Root, Run: runOSTool(env.Stderr), Image: img})
	if err != nil {
		log.Error("OS engine", "err", err)
		return 1
	}
	st, err := state.NewStore(env.Paths.StateDir)
	if err != nil {
		log.Error("state directory", "err", err)
		return 1
	}
	bin, _ := os.Executable()
	if bin == "" {
		bin = "/usr/local/bin/meteorcli"
	}
	g := osupdate.Guard{Paths: env.Paths, Store: st, Owner: env.Owner, Engine: eng, Bin: bin, Log: log,
		BootID: func() string { return osupdate.BootID(env.Paths.Root) },
		Run: func(ctx context.Context, name string, args ...string) ([]byte, error) {
			return runOSTool(env.Stderr)(ctx, nil, name, args...)
		}}
	if *expire {
		err = g.Expire(ctx, *release)
	} else {
		err = g.Arm(ctx)
	}
	if err != nil {
		log.Error("OS guard", "err", err)
		return 1
	}
	return 0
}
