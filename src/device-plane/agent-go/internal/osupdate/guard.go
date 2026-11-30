package osupdate

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/state"
)

// GuardUnit is the transient timer unit that expires an unconfirmed OS.
const GuardUnit = "meteorcli-os-guard-expire"

// guardGrace is added to the commit timeout: the agent rolls back by itself
// at the timeout; the guard only acts when the agent could not.
const guardGrace = 5 * time.Minute

// Guard is the root side's safety net (meteorcli-os-guard.service at boot):
// when the agent dies or hangs on a new OS, nothing would commit it and
// nothing would roll it back. Mender returns to the old slot only on a
// reboot, and Kairos keeps any OS that booted. The guard arms a timer that
// rolls back and reboots if the update is still unconfirmed when it fires.
type Guard struct {
	Paths  config.Paths
	Store  *state.Store
	Owner  config.Owner
	Engine osengine.Engine
	// Run executes systemd-run and systemctl.
	Run    func(ctx context.Context, name string, args ...string) ([]byte, error)
	Bin    string
	Log    *slog.Logger
	BootID func() string
}

// guardRetry is how long the expiry waits before trying again when it could
// not select the previous OS.
const guardRetry = 60 * time.Second

// waiting reports whether r waits for confirmation in this boot. An unknown
// boot id is an error, never taken for a reboot.
func (g Guard) waiting(r Record) (bool, error) {
	if (r.Phase != PhaseRebooting && r.Phase != PhaseVerifying) || r.BootID == "" || r.Lost {
		return false, nil
	}
	cur := g.BootID()
	if cur == "" {
		return false, errors.New("cannot read this boot's id")
	}
	return r.BootID != cur, nil
}

// Arm runs at boot: it starts the expiry timer when an update waits.
func (g Guard) Arm(ctx context.Context) error {
	r, err := LoadRecord(g.Store)
	if err != nil {
		return err
	}
	wait, err := g.waiting(r)
	if err != nil {
		return err
	}
	if !wait {
		g.Log.Info("no OS update waits for confirmation")
		return nil
	}
	timeout := r.CommitTimeout
	if timeout <= 0 {
		timeout = DefaultCommitTimeout
	}
	after := time.Duration(timeout)*time.Second + guardGrace
	// The expiry service restarts while it fails (it could not select the
	// previous OS): it reboots only once the fallback is armed.
	_, err = g.Run(ctx, "systemd-run", "--unit="+GuardUnit, "--collect", "--quiet",
		fmt.Sprintf("--on-active=%ds", int(after.Seconds())), "--timer-property=AccuracySec=10s",
		"--property=Restart=on-failure", fmt.Sprintf("--property=RestartSec=%ds", int(guardRetry.Seconds())),
		"--", g.Bin, "os", "guard", "--expire", "--release", r.ReleaseID)
	if err != nil {
		return fmt.Errorf("arm the OS guard: %w", err)
	}
	g.Log.Info("OS guard armed", "os", r.Target, "after", after)
	return nil
}

// Expire runs when the timer fires: if the same update still waits, roll
// back and reboot. The decision and its record are made under the admission
// lock the agent's commit takes too, re-reading the record and the engine
// inside it, so a commit that lands at the same moment is never undone.
func (g Guard) Expire(ctx context.Context, release string) error {
	var r, before Record
	err := Admit(g.Store, func() error {
		var err error
		if r, err = LoadRecord(g.Store); err != nil {
			return err
		}
		wait, err := g.waiting(r)
		if err != nil {
			return err
		}
		if !wait || r.ReleaseID != release {
			g.Log.Info("the OS update was confirmed or finished; nothing to do", "phase", r.Phase)
			r = Record{}
			return nil
		}
		st, err := g.Engine.State(ctx)
		if err == nil && st.Booted == r.Target && st.Caps.ExplicitCommit && !st.Pending {
			g.Log.Info("the new OS is already committed")
			r = Record{}
			return nil
		}
		g.Log.Warn("the agent did not confirm the new OS in time; rolling back", "os", r.Target)
		if err := g.Engine.Rollback(ctx); err != nil {
			if !g.Engine.Caps().ExplicitCommit {
				// Kairos keeps any OS that booted: rebooting without the fallback
				// selected would boot this OS again. Fail, and the unit retries.
				return fmt.Errorf("select the previous OS: %w", err)
			}
			// Mender: an uncommitted trial returns to the old slot on reboot anyway.
			g.Log.Warn("engine rollback failed; rebooting without committing", "err", err)
		}
		before = r
		r.LastError = "The agent did not confirm the new OS in time; the guard rolled it back."
		r.BootID = g.BootID()
		r.Phase, r.Since = PhaseRollingBack, time.Now().UTC()
		if err := g.save(r); err != nil {
			g.Log.Error("save the OS update state", "err", err)
		}
		return nil
	})
	if err != nil || r.Phase != PhaseRollingBack {
		return err
	}
	if _, err := g.Run(ctx, "systemctl", "--no-block", "reboot"); err != nil {
		// Put the waiting record back, so the unit's retry reaches the reboot again.
		if serr := g.save(before); serr != nil {
			g.Log.Error("restore the OS update state", "err", serr)
		}
		return fmt.Errorf("reboot: %w", err)
	}
	return nil
}

// save writes r (as root) and gives the file back to the agent.
func (g Guard) save(r Record) error {
	if err := SaveRecord(g.Store, r); err != nil {
		return err
	}
	_ = g.Owner.Agent(g.Store.Dir() + "/" + recordFile)
	return nil
}
