package osupdate

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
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
	// Uptime is this boot's uptime in seconds (nil: the verification window
	// is not checked).
	Uptime func() float64
}

// guardRetry is how long the expiry waits before trying again when it could
// not select the previous OS.
const guardRetry = 60 * time.Second

// waiting reports whether r waits for confirmation in this boot, and this
// boot's id. An unknown boot id is an error, never taken for a reboot.
//
// An installing record counts too: its BootID is the boot the install began
// in, so a power cut after the engine staged the image but before rebooting
// was saved still leaves a record the guard can see from the next boot.
// Expire acts on one only when the new OS is what booted.
func (g Guard) waiting(r Record) (bool, string, error) {
	switch {
	case r.Phase != PhaseInstalling && r.Phase != PhaseRebooting && r.Phase != PhaseVerifying:
		return false, "", nil
	case r.BootID == "" || r.Lost:
		return false, "", nil
	}
	cur := g.BootID()
	if cur == "" {
		return false, "", errors.New("cannot read this boot's id")
	}
	return r.BootID != cur, cur, nil
}

// Arm runs at boot: it starts the expiry timer when an update waits.
func (g Guard) Arm(ctx context.Context) error {
	r, err := loadRecord(g.Store, false, g.Owner.Agent)
	if err != nil {
		return err
	}
	g.handBack()
	wait, _, err := g.waiting(r)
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
//
// The rollback is saved (rolling_back) before the engine is changed, and
// again once the previous OS is selected. A failure returns an error and the
// unit runs Expire again: in the same boot, a rollback record resumes where
// it stopped (select the previous OS, or only ask for the reboot again); in
// another boot, the reboot happened and there is nothing to do.
func (g Guard) Expire(ctx context.Context, release string) error {
	reboot := false
	err := Admit(g.Store, func() error {
		r, err := loadRecord(g.Store, true, g.Owner.Agent)
		if err != nil {
			return err
		}
		g.handBack()
		if r.Phase == PhaseRollingBack && !r.Lost && !r.Repin && r.ReleaseID == release && r.BootID != "" {
			cur := g.BootID()
			if cur == "" {
				return errors.New("cannot read this boot's id")
			}
			if cur != r.BootID {
				g.Log.Info("the OS rollback already rebooted; nothing to do")
				return nil
			}
			if !r.Fallback {
				if err := g.selectFallback(ctx); err != nil {
					return err
				}
				r.Fallback = true
				if err := g.save(r); err != nil {
					g.Log.Error("save the OS rollback", "err", err)
				}
			}
			reboot = true
			return nil
		}
		wait, boot, err := g.waiting(r)
		if err != nil {
			return err
		}
		if !wait || r.ReleaseID != release {
			g.Log.Info("the OS update was confirmed or finished; nothing to do", "phase", r.Phase)
			return nil
		}
		if open := g.windowLeft(r, boot); open > 0 {
			// The agent's own commit window in this boot is still open: it decides
			// first. The unit tries again once that window has closed.
			return fmt.Errorf("the agent's verification window is open for %ds more; checking again then", int(open.Seconds())+1)
		}
		st, err := g.Engine.State(ctx)
		if err != nil {
			// Never roll back blind: the commit may have succeeded and only its
			// record failed. The unit tries again.
			return fmt.Errorf("read the OS engine state: %w", err)
		}
		if st.Booted == r.Target && st.Caps.ExplicitCommit && !st.Pending {
			g.Log.Info("the new OS is already committed")
			return nil
		}
		if r.Phase == PhaseInstalling && st.Booted != r.Target {
			// The install began in another boot and the new OS is not what runs:
			// it may still be installing on the old OS. The agent handles it.
			g.Log.Info("the OS update was not booted yet; nothing to do", "os", st.Booted)
			return nil
		}
		if r.From != "" && st.Booted == r.From && !st.Pending {
			// The bootloader already returned to the previous OS; the agent
			// records that when it runs.
			g.Log.Info("the device already runs the previous OS", "os", r.From)
			return nil
		}
		g.Log.Warn("the agent did not confirm the new OS in time; rolling back", "os", r.Target)
		r.LastError = "The agent did not confirm the new OS in time; the guard rolled it back."
		r.BootID, r.Fallback = boot, false
		r.Phase, r.Since = PhaseRollingBack, time.Now().UTC()
		if err := g.save(r); err != nil {
			return fmt.Errorf("save the OS rollback: %w", err)
		}
		if err := g.selectFallback(ctx); err != nil {
			return err
		}
		r.Fallback = true
		if err := g.save(r); err != nil {
			g.Log.Error("save the OS rollback", "err", err)
		}
		reboot = true
		return nil
	})
	if err != nil || !reboot {
		return err
	}
	if _, err := g.Run(ctx, "systemctl", "--no-block", "reboot"); err != nil {
		// The rollback record stays: the unit's retry in this boot asks only
		// for the reboot.
		return fmt.Errorf("reboot: %w", err)
	}
	return nil
}

// windowLeft is how long the agent's verification window in this boot (boot)
// stays open; 0 when it is closed, or when verification has not begun in it.
func (g Guard) windowLeft(r Record, boot string) time.Duration {
	if g.Uptime == nil || r.Phase != PhaseVerifying || r.VerifyBootID != boot {
		return 0
	}
	timeout := r.CommitTimeout
	if timeout <= 0 {
		timeout = DefaultCommitTimeout
	}
	left := r.VerifyStart + float64(timeout) - g.Uptime()
	if left <= 0 {
		return 0
	}
	return time.Duration(left * float64(time.Second))
}

// selectFallback makes the previous OS the next boot's.
func (g Guard) selectFallback(ctx context.Context) error {
	if err := g.Engine.Rollback(ctx); err != nil {
		if !g.Engine.Caps().ExplicitCommit {
			// Kairos keeps any OS that booted: rebooting without the fallback
			// selected would boot this OS again. Fail, and the unit retries.
			return fmt.Errorf("select the previous OS: %w", err)
		}
		// Mender: an uncommitted trial returns to the old slot on reboot anyway.
		g.Log.Warn("engine rollback failed; rebooting without committing", "err", err)
	}
	return nil
}

// handBack gives os-update.json to the agent: a record the root side
// replaced (a damaged file becomes a Lost record) must stay readable by it.
func (g Guard) handBack() {
	path := filepath.Join(g.Store.Dir(), recordFile)
	if _, err := os.Stat(path); err == nil {
		_ = g.Owner.Agent(path)
	}
}

// save writes r (as root), owned by the agent before it is published: the
// agent must always be able to read the record to resume the swap.
func (g Guard) save(r Record) error { return saveRecord(g.Store, r, g.Owner.Agent) }
