package osupdate

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"os"
	"sort"
	"strings"
	"time"

	"meteorcloud/meteorcli/internal/localrpc"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/state"
)

// Report statuses (common.json software_report_item sync_status).
const (
	StatusInSync     = "in_sync"
	StatusUpdating   = "updating"
	StatusFailed     = "failed"
	StatusRolledBack = "rolled_back"
)

// rebootRetry is how long a requested reboot may take before it is asked again.
const rebootRetry = 10 * time.Minute

// maxAttempts is how many cycles a failing step that may pass later (a
// download, which resumes; a registry credential; a Kairos re-pin) is
// retried before the update fails.
const maxAttempts = 20

// Caller is the root helper (helper.Client).
type Caller interface {
	Call(ctx context.Context, op string, params, out any) error
}

// Target is the desired os_update item.
type Target struct {
	ReleaseID  string
	Version    string
	Revision   int
	ArtifactID string
	SHA256     string
	Spec       Spec
	// Previous is the spec of the OS release applied before (nil if none).
	Previous *Spec
}

// Result is what to report for the os workload.
type Result struct {
	Status  string
	Percent int
	Phase   Phase
	Error   string
	Healthy bool
	// Reboot asks the caller to reboot once the report is sent.
	Reboot bool
	// Applied: the target release now runs and is committed.
	Applied bool
	// Committed is an earlier release this call finished and committed while
	// another one is desired (nil otherwise): the device runs it now, so it is
	// the installed OS and the rollback target of the next update.
	Committed *Record
}

// Deps is what the manager works with; tests replace each piece.
type Deps struct {
	Helper Caller
	Store  *state.Store
	Log    *slog.Logger
	// Download fetches the artifact (resuming a partial one) and returns when
	// it is complete and matches sha256. progress gets 0-100.
	Download func(ctx context.Context, artifactID, sha256 string) error
	// RemoveArtifact deletes a downloaded image once it is no longer needed.
	RemoveArtifact func(artifactID string)
	// PullCredential is a short-lived registry password for the os workload (Kairos).
	PullCredential func(ctx context.Context) (username, password string, err error)
	// Health returns each installed app workload's health (healthy, unhealthy,
	// ...), keyed by workload; a workload that is no longer installed is not in
	// it. after is true on the new OS: workloads the swap lost (systemd units
	// live on the root filesystem) are installed again before they are checked.
	Health func(ctx context.Context, after bool) map[string]string
	// Persistence checks that identity, state and the agent live on storage
	// that survives an OS swap; nil error when they do.
	Persistence func() error
	// AgentUpdatePending reports an agent self-update in progress.
	AgentUpdatePending func() bool
	BootID             func() string
	Uptime             func() float64
	Now                func() time.Time
}

// Manager runs the state machine. One Handle at a time (the deploy cycle).
type Manager struct {
	Deps
}

// helperResponse is the helper's answer to os.* (osengine.Response).
type helperResponse = osengine.Response

// call runs an os.* operation.
func (m *Manager) call(ctx context.Context, op string, req map[string]any) (helperResponse, error) {
	var resp helperResponse
	// Wait as long as the helper lets the engine run (an install writes a
	// whole slot), not the default for helper calls.
	limit := osengine.ShortTimeout
	if op == osengine.OpInstall {
		limit = osengine.InstallTimeout
	}
	ctx, cancel := context.WithTimeout(ctx, limit+2*time.Minute)
	defer cancel()
	if err := m.Helper.Call(ctx, "os."+op, req, &resp); err != nil {
		return resp, err
	}
	if resp.State != nil {
		m.remember(*resp.State, "")
	}
	if !resp.OK {
		return resp, errors.New(resp.Error)
	}
	return resp, nil
}

// Refresh asks the engine for its state and caches it for the heartbeat.
func (m *Manager) Refresh(ctx context.Context) (osengine.State, error) {
	resp, err := m.call(ctx, osengine.OpState, map[string]any{})
	if err != nil {
		m.remember(osengine.State{}, err.Error())
		return osengine.State{}, err
	}
	if resp.State == nil {
		return osengine.State{}, errors.New("the OS engine returned no state")
	}
	return *resp.State, nil
}

// RefreshIfStale refreshes the cached state once per boot.
func (m *Manager) RefreshIfStale(ctx context.Context) {
	if s, ok := LoadStatus(m.Store); ok && s.BootID == m.BootID() && s.Error == "" {
		return
	}
	if _, err := m.Refresh(ctx); err != nil {
		m.Log.Warn("could not read the OS engine state", "err", err)
	}
}

func (m *Manager) remember(st osengine.State, problem string) {
	s := Status{BootID: m.BootID(), CheckedAt: m.Now().UTC(), Engine: st.Engine, Version: st.EngineVersion,
		Device: st.DeviceType, Booted: st.Booted, Slot: st.ActiveSlot, Pending: st.Pending,
		Explicit: st.Caps.ExplicitCommit, Error: problem}
	if problem != "" {
		if old, ok := LoadStatus(m.Store); ok {
			old.Error, old.CheckedAt = problem, s.CheckedAt
			s = old
		}
	}
	if err := saveStatus(m.Store, s); err != nil {
		m.Log.Warn("save OS status", "err", err)
	}
}

func (m *Manager) save(r *Record, phase Phase) error {
	r.Phase, r.Since = phase, m.Now().UTC()
	return SaveRecord(m.Store, *r)
}

// Handle advances the update towards t and returns what to report. It is
// called once per deploy cycle; a step that must wait (the reboot, the
// health gate) returns and continues in a later cycle.
func (m *Manager) Handle(ctx context.Context, t Target) Result {
	rec, err := LoadRecord(m.Store)
	if err != nil {
		return Result{Status: StatusUpdating, Error: "Cannot read the OS update state: " + err.Error()}
	}
	st, err := m.Refresh(ctx)
	if err != nil {
		if rec.Phase.Active() {
			return m.engineDown(rec, err)
		}
		return Result{Status: StatusFailed, Error: "Cannot read the OS engine state: " + err.Error()}
	}

	if rec.Phase.Active() && !rec.same(t.ReleaseID, t.Revision) {
		if rec.Phase != PhaseDownloading {
			// The swap has begun: finish it before anything else. Its outcome
			// is not this release's: t stays "updating" until its own update.
			prev := m.step(ctx, rec, st)
			res := Result{Status: StatusUpdating, Phase: prev.Phase, Percent: 0, Reboot: prev.Reboot,
				Error: "Finishing an earlier OS update first.", Committed: m.committed(prev)}
			if rec.Target != "" {
				res.Error = fmt.Sprintf("Finishing the OS update to %s first.", rec.Target)
			}
			if prev.Error != "" {
				res.Error += " " + prev.Error
			}
			return res
		}
		m.Log.Info("desired OS release changed during the download; starting over", "from", rec.Target, "to", t.Spec.ArtifactName)
		if m.RemoveArtifact != nil && rec.ArtifactID != "" && rec.ArtifactID != t.ArtifactID {
			m.RemoveArtifact(rec.ArtifactID)
		}
		rec = Record{}
	}
	if rec.Phase.Active() {
		return m.step(ctx, rec, st)
	}
	if rec.same(t.ReleaseID, t.Revision) && (rec.Phase == PhaseFailed || rec.Phase == PhaseRolledBack) {
		return m.finished(rec)
	}
	return m.start(ctx, t, st, rec)
}

// Resume advances an update whose release is no longer desired (cancelled,
// or the os workload removed). A download is dropped; a swap that has begun
// is finished, because the device must end on a committed OS either way. It
// returns false when there is nothing to do.
func (m *Manager) Resume(ctx context.Context) (Result, bool) {
	rec, err := LoadRecord(m.Store)
	if err != nil || !rec.Phase.Active() {
		return Result{}, false
	}
	if rec.Phase == PhaseDownloading {
		m.Log.Info("OS release no longer desired; dropping its download", "to", rec.Target)
		if m.RemoveArtifact != nil && rec.ArtifactID != "" {
			m.RemoveArtifact(rec.ArtifactID)
		}
		rec.LastError = "The OS release was cancelled during the download."
		_ = m.save(&rec, PhaseFailed)
		return Result{}, false
	}
	st, err := m.Refresh(ctx)
	if err != nil {
		return m.engineDown(rec, err), true
	}
	res := m.step(ctx, rec, st)
	res.Committed = m.committed(res)
	return res, true
}

// committed is the saved record of the release res committed, nil when res
// committed nothing.
func (m *Manager) committed(res Result) *Record {
	if !res.Applied {
		return nil
	}
	r, err := LoadRecord(m.Store)
	if err != nil || r.Phase != PhaseCommitted {
		return nil
	}
	return &r
}

// engineDown is the result for an active record while the engine's state
// cannot be read. A reboot that was asked for in this very boot (and whose
// next boot is set) did not happen: ask again. Anything else waits, because
// only the engine can say what a different boot runs.
func (m *Manager) engineDown(rec Record, err error) Result {
	rebootSet := rec.Phase == PhaseRebooting || (rec.Phase == PhaseRollingBack && rec.Fallback)
	if rebootSet && !rec.Repin && !rec.Lost && rec.BootID != "" && m.BootID() == rec.BootID {
		return m.awaitReboot(rec)
	}
	return m.progress(rec, "Waiting for the OS engine: "+err.Error())
}

// start begins an update to t, or reports it as installed. prev is the last
// record (a finished or failed update).
func (m *Manager) start(ctx context.Context, t Target, st osengine.State, prev Record) Result {
	spec := t.Spec
	if spec.Engine == st.Engine && st.Booted == spec.ArtifactName && spec.ArtifactName != "" && !st.Pending {
		rec := Record{ReleaseID: t.ReleaseID, Revision: t.Revision, Version: t.Version, Engine: st.Engine, Target: spec.ArtifactName, From: st.Booted}
		_ = m.save(&rec, PhaseCommitted)
		return Result{Status: StatusInSync, Percent: 100, Phase: PhaseCommitted, Healthy: true, Applied: true}
	}
	fail := func(msg string) Result {
		rec := Record{ReleaseID: t.ReleaseID, Revision: t.Revision, Version: t.Version, Engine: st.Engine, Target: spec.ArtifactName,
			From: st.Booted, LastError: msg}
		_ = m.save(&rec, PhaseFailed)
		return Result{Status: StatusFailed, Phase: PhaseFailed, Error: msg}
	}
	switch {
	case !osengine.ValidArtifactName(spec.ArtifactName):
		return fail("The release has no valid artifact_name.")
	case spec.Engine != st.Engine:
		return fail(fmt.Sprintf("This device's OS engine is %s; the release is for %s.", st.Engine, spec.Engine))
	case st.Pending:
		if res, ok := m.adoptStaged(ctx, t, st, prev); ok {
			return res
		}
		msg := "An earlier OS update is installed but not committed; reboot or roll it back first."
		if prev.ArtifactID != "" {
			// Keep the record that names the staged image, so a later deploy of
			// that image can still adopt it; nothing changed on the device.
			return Result{Status: StatusFailed, Phase: PhaseFailed, Error: msg}
		}
		return fail(msg)
	case m.AgentUpdatePending != nil && m.AgentUpdatePending():
		return Result{Status: StatusUpdating, Phase: PhaseIdle, Error: "Waiting for the agent update to finish."}
	}
	rec := Record{ReleaseID: t.ReleaseID, Revision: t.Revision, Version: t.Version, Engine: st.Engine,
		Target: spec.ArtifactName, From: st.Booted, CommitTimeout: spec.CommitTimeout}
	if t.Previous != nil {
		rec.Previous = t.Previous.OCIRef()
	}
	switch kind := sourceKind(st.Caps); kind {
	case osengine.SourceFile:
		if t.ArtifactID == "" || len(t.SHA256) != 64 {
			return fail("The release has no OS image file (artifact) with a checksum.")
		}
		rec.ArtifactID, rec.SHA256 = t.ArtifactID, strings.ToLower(t.SHA256)
		if err := m.save(&rec, PhaseDownloading); err != nil {
			return Result{Status: StatusFailed, Error: "Cannot save the OS update state: " + err.Error()}
		}
	case osengine.SourceOCI:
		if rec.OCIRef = spec.OCIRef(); !osengine.ValidOCIRef(rec.OCIRef) {
			return fail("The release has no OS image pinned by digest.")
		}
		// The engine pulls the image itself: straight to the swap.
		waiting, err := m.enterInstall(&rec)
		switch {
		case err != nil:
			return Result{Status: StatusFailed, Error: "Cannot save the OS update state: " + err.Error()}
		case waiting:
			return Result{Status: StatusUpdating, Phase: PhaseIdle, Error: "Waiting for the agent update to finish."}
		}
	default:
		return fail("This device's OS engine takes no source this agent knows.")
	}
	m.Log.Info("OS update started", "from", rec.From, "to", rec.Target, "engine", rec.Engine)
	return m.step(ctx, rec, st)
}

// adoptStaged continues with an image an earlier attempt installed but never
// rebooted into (it failed while the engine kept going, for example), when
// that is provably t's image: the earlier record has the same artifact and
// checksum, the same engine and artifact name, and the device still runs the
// OS that attempt started from. The image is not installed again.
func (m *Manager) adoptStaged(ctx context.Context, t Target, st osengine.State, prev Record) (Result, bool) {
	spec := t.Spec
	if !st.Caps.ExplicitCommit || prev.Phase.Active() || prev.Engine != st.Engine ||
		prev.Target != spec.ArtifactName || prev.From == "" || st.Booted != prev.From ||
		prev.ArtifactID == "" || prev.ArtifactID != t.ArtifactID ||
		len(prev.SHA256) != 64 || !strings.EqualFold(prev.SHA256, t.SHA256) {
		return Result{}, false
	}
	rec := Record{ReleaseID: t.ReleaseID, Revision: t.Revision, Version: t.Version, Engine: st.Engine,
		Target: spec.ArtifactName, From: prev.From, CommitTimeout: spec.CommitTimeout,
		ArtifactID: t.ArtifactID, SHA256: strings.ToLower(t.SHA256),
		Baseline: prev.Baseline, PreHealth: prev.PreHealth}
	waiting, err := m.enterInstall(&rec)
	switch {
	case err != nil:
		return Result{Status: StatusFailed, Error: "Cannot save the OS update state: " + err.Error()}, true
	case waiting:
		return Result{Status: StatusUpdating, Phase: PhaseIdle, Error: "Waiting for the agent update to finish."}, true
	}
	m.Log.Info("the OS image an earlier attempt installed is this release's; continuing with it", "to", rec.Target)
	return m.install(ctx, rec, st), true
}

// enterInstall moves rec into the swap (installing) unless an agent
// self-update holds the device. The check and the save happen under the
// admission lock that update_agent takes too, so the two cannot both start.
func (m *Manager) enterInstall(rec *Record) (waiting bool, err error) {
	err = Admit(m.Store, func() error {
		if m.AgentUpdatePending != nil && m.AgentUpdatePending() {
			waiting = true
			return nil
		}
		// The boot the install begins in: if the new OS boots before rebooting
		// is saved (a power cut), the guard still sees an unconfirmed swap.
		rec.Attempts, rec.BootID = 0, m.BootID()
		return m.save(rec, PhaseInstalling)
	})
	return waiting, err
}

// ErrPermanent marks a download error that retrying cannot fix (wrong
// checksum, no space); Download wraps it.
var ErrPermanent = errors.New("permanent")

func permanent(err error) bool { return errors.Is(err, ErrPermanent) }

func sourceKind(c osengine.Caps) string {
	if len(c.Sources) == 0 {
		return ""
	}
	return c.Sources[0]
}

// step runs the record's current phase, and the next ones while they need
// no waiting.
func (m *Manager) step(ctx context.Context, rec Record, st osengine.State) Result {
	if rec.Lost {
		return m.recoverLost(ctx, rec, st)
	}
	for {
		switch rec.Phase {
		case PhaseDownloading:
			err := m.Download(ctx, rec.ArtifactID, rec.SHA256)
			if err != nil {
				if ctx.Err() != nil {
					return m.progress(rec, "The download was interrupted; it resumes next time.")
				}
				if rec.Attempts++; rec.Attempts < maxAttempts && !permanent(err) {
					_ = SaveRecord(m.Store, rec)
					return m.progress(rec, fmt.Sprintf("Download attempt %d failed (%v); it resumes next time.", rec.Attempts, err))
				}
				return m.failed(&rec, "Download failed: "+err.Error())
			}
			waiting, err := m.enterInstall(&rec)
			switch {
			case err != nil:
				return m.failed(&rec, err.Error())
			case waiting:
				return m.progress(rec, "The OS image is downloaded; waiting for the agent update to finish.")
			}
		case PhaseInstalling:
			return m.install(ctx, rec, st)
		case PhaseRebooting:
			switch m.bootOf(rec) {
			case bootUnknown:
				return m.progress(rec, "Waiting to read this boot's id.")
			case bootSame:
				return m.awaitReboot(rec)
			}
			if st.Booted != rec.Target {
				return m.bootedOther(ctx, rec, st)
			}
			next, changed, err := m.beginVerify(rec)
			if changed {
				return m.progress(next, "The OS update changed while it was being checked.")
			}
			if err != nil {
				return m.failed(&rec, err.Error())
			}
			rec = next
		case PhaseVerifying:
			return m.verify(ctx, rec, st)
		case PhaseRollingBack:
			if rec.Repin {
				// Kairos runs the previous OS; installing it again failed before.
				return m.bootedOther(ctx, rec, st)
			}
			switch m.bootOf(rec) {
			case bootUnknown:
				return m.progress(rec, "Waiting to read this boot's id.")
			case bootSame:
				if !rec.Fallback {
					// Saved before the previous OS was selected: select it now.
					return m.rollBack(ctx, rec, st)
				}
				return m.awaitReboot(rec)
			}
			return m.bootedOther(ctx, rec, st)
		default:
			return m.finished(rec)
		}
	}
}

// install writes the inactive slot and asks for the reboot. A restart can
// land here after the engine already acted (power lost before rebooting was
// saved), so the live state decides first: the target already runs (a trial
// boot: verify it), the image is staged and waits for the reboot, or nothing
// happened yet (install).
func (m *Manager) install(ctx context.Context, rec Record, st osengine.State) Result {
	if rec.From == "" {
		rec.From = st.Booted
	}
	switch {
	case rec.Target != rec.From && st.Booted == rec.Target:
		m.Log.Info("the new OS already runs; verifying it", "os", rec.Target)
		next, changed, err := m.beginVerify(rec)
		if changed {
			return m.progress(next, "The OS update changed while it was being checked.")
		}
		if err != nil {
			return m.failed(&rec, err.Error())
		}
		return m.verify(ctx, next, st)
	case st.Booted == rec.From && (st.Pending || (rec.OCIRef != "" && st.Staged == rec.OCIRef)):
		m.Log.Info("the OS image is already installed; rebooting into it", "to", rec.Target)
		return m.staged(rec)
	}
	req := map[string]any{"engine": rec.Engine}
	if rec.OCIRef != "" {
		req["oci_ref"] = rec.OCIRef
		if m.PullCredential != nil {
			user, pass, err := m.PullCredential(ctx)
			if err != nil {
				if rec.Attempts++; rec.Attempts < maxAttempts && ctx.Err() == nil {
					_ = SaveRecord(m.Store, rec)
					return m.progress(rec, fmt.Sprintf("No registry credential for the OS image yet (%v); trying again next time.", err))
				}
				return m.failed(&rec, "No registry credential for the OS image: "+err.Error())
			}
			req["username"], req["password"] = user, pass
		}
	} else {
		req["artifact_id"], req["sha256"] = rec.ArtifactID, rec.SHA256
	}
	if !rec.Baseline {
		// The health before the swap, kept before the engine acts so a restart
		// after the install still has it.
		if m.Health != nil {
			rec.PreHealth = m.Health(ctx, false)
		}
		rec.Baseline = true
		if err := SaveRecord(m.Store, rec); err != nil {
			return m.failed(&rec, "Cannot save the OS update state: "+err.Error())
		}
	}
	m.Log.Info("installing the OS image into the inactive slot", "to", rec.Target)
	if _, err := m.call(ctx, osengine.OpInstall, req); err != nil {
		if ctx.Err() != nil {
			// The agent is stopping; the unit may still run. Look again next time.
			return m.progress(rec, "The install was interrupted; it is checked again next time.")
		}
		if stillInstalling(err) {
			// The engine is still writing the slot (an earlier call stopped
			// waiting for it): the next cycle asks the engine again, and a
			// staged image goes on to the reboot without a second install.
			return m.progress(rec, "The OS engine is still installing the image.")
		}
		return m.failed(&rec, "Install failed: "+err.Error())
	}
	m.Log.Info("OS image installed; rebooting into it", "to", rec.Target)
	return m.staged(rec)
}

// beginVerify moves rec into verifying, with this boot's commit window. It
// happens under the admission lock, and only while the saved record is still
// rec's update in rec's phase: the guard may have started a rollback
// meanwhile, and its record must stay. changed returns the saved record then.
func (m *Manager) beginVerify(rec Record) (next Record, changed bool, err error) {
	boot := m.BootID()
	if boot == "" {
		return rec, false, errors.New("cannot read this boot's id")
	}
	next = rec
	err = Admit(m.Store, func() error {
		disk, err := LoadRecordLocked(m.Store)
		if err != nil {
			return err
		}
		if disk.Phase != rec.Phase || !disk.same(rec.ReleaseID, rec.Revision) || disk.BootID != rec.BootID {
			next, changed = disk, true
			return nil
		}
		next.VerifyStart, next.VerifyBootID = m.Uptime(), boot
		return m.save(&next, PhaseVerifying)
	})
	return next, changed, err
}

// stillInstalling reports an install that is still running, or whose answer
// was lost (the call timed out while the engine kept going).
func stillInstalling(err error) bool {
	if localrpc.CodeOf(err) == localrpc.CodeRunning {
		return true
	}
	var ne net.Error
	return errors.Is(err, context.DeadlineExceeded) || errors.Is(err, os.ErrDeadlineExceeded) || (errors.As(err, &ne) && ne.Timeout())
}

// staged saves that the image waits for the reboot, and asks for it. When
// the boot id cannot be read or the save fails, the record stays installing:
// the next cycle sees the staged image (the engine's pending flag, or for
// Kairos the image it staged in this boot) and tries again without
// installing it again.
func (m *Manager) staged(rec Record) Result {
	boot := m.BootID()
	if boot == "" {
		return m.progress(rec, "The OS image is installed, but this boot's id cannot be read; trying again.")
	}
	next := rec
	next.BootID, next.Attempts = boot, 0
	if err := m.save(&next, PhaseRebooting); err != nil {
		return m.progress(rec, "The OS image is installed, but saving that failed ("+err.Error()+"); trying again.")
	}
	res := m.progress(next, "")
	res.Reboot = true
	return res
}

// bootObservation is what the boot id says about the reboot rec asked for.
type bootObservation int

const (
	// bootSame: the device still runs the boot that asked for the reboot.
	bootSame bootObservation = iota
	// bootOther: it rebooted since.
	bootOther
	// bootUnknown: this boot's id cannot be read; nothing can be concluded.
	bootUnknown
)

func (m *Manager) bootOf(rec Record) bootObservation {
	cur := m.BootID()
	switch {
	case cur == "":
		return bootUnknown
	case cur == rec.BootID:
		return bootSame
	}
	return bootOther
}

// awaitReboot asks for the reboot again when it did not happen.
func (m *Manager) awaitReboot(rec Record) Result {
	res := m.progress(rec, "")
	if m.Now().Sub(rec.Since) > rebootRetry {
		res.Reboot = true
		res.Error = "The reboot did not happen; asking again."
	}
	return res
}

// verify is the health gate on the new OS: it commits when every check
// passes, and rolls back when they do not pass within the commit timeout.
func (m *Manager) verify(ctx context.Context, rec Record, st osengine.State) Result {
	if st.Booted != rec.Target {
		return m.bootedOther(ctx, rec, st)
	}
	cur := m.BootID()
	if cur == "" {
		// Which boot this is decides the commit window: never guess it.
		return m.progress(rec, "Waiting to read this boot's id.")
	}
	if rec.VerifyBootID != cur {
		// Verification began in an earlier boot: this boot gets a full window.
		// Under the admission lock, and only while the record is still this
		// attempt: the guard may have started a rollback meanwhile.
		earlier, changed := rec.VerifyBootID, false
		err := Admit(m.Store, func() error {
			disk, err := LoadRecordLocked(m.Store)
			if err != nil {
				return err
			}
			if disk.Phase != PhaseVerifying || !disk.same(rec.ReleaseID, rec.Revision) || disk.VerifyBootID != earlier {
				rec, changed = disk, true
				return nil
			}
			rec.VerifyStart, rec.VerifyBootID = m.Uptime(), cur
			return m.save(&rec, PhaseVerifying)
		})
		if changed {
			return m.progress(rec, "The OS update changed while it was being checked.")
		}
		if err != nil {
			m.Log.Warn("save the OS verification window", "err", err)
		}
	}
	problem := ""
	// An engine with an explicit commit that has nothing pending already
	// committed this OS (the record could not be saved afterwards): finish,
	// without asking the gate again.
	if !(st.Caps.ExplicitCommit && !st.Pending) {
		problem = m.gate(ctx, rec)
		if problem == "" && m.windowClosed(rec) {
			// A check that passed late (or a slow one that returned after the
			// deadline) does not commit: the window is the rule, and the guard
			// may be about to roll back.
			problem = "the checks passed only after the commit window had closed"
		}
	}
	if problem == "" {
		// The commit and its record are one step under the admission lock, so
		// the guard's expiry (which takes it too) cannot roll back between them.
		var saveErr error
		var changed *Record
		lockErr := Admit(m.Store, func() error {
			cur, err := LoadRecordLocked(m.Store)
			if err != nil {
				return err
			}
			if cur.Phase != PhaseVerifying || !cur.same(rec.ReleaseID, rec.Revision) {
				// Another step owns the update now (the guard's rollback): leave
				// the next action to it.
				changed = &cur
				return nil
			}
			if st.Caps.ExplicitCommit && st.Pending {
				if _, err := m.call(ctx, osengine.OpCommit, map[string]any{"engine": rec.Engine}); err != nil {
					problem = "Commit failed: " + err.Error()
					return nil
				}
			}
			done := rec
			done.LastError = ""
			if saveErr = m.save(&done, PhaseCommitted); saveErr == nil {
				rec = done
			}
			return nil
		})
		if changed != nil {
			return m.progress(*changed, "The OS update changed while it was being committed.")
		}
		if lockErr != nil && problem == "" {
			problem = lockErr.Error()
		}
		if problem == "" && saveErr != nil {
			m.Log.Error("save the committed OS update", "err", saveErr)
			// rec still holds the saved phase (verifying).
			return m.progress(rec, "The new OS is committed, but saving that failed ("+saveErr.Error()+"); trying again next time.")
		}
	}
	if problem == "" {
		if m.RemoveArtifact != nil && rec.ArtifactID != "" {
			m.RemoveArtifact(rec.ArtifactID)
		}
		m.Log.Info("OS update committed", "os", rec.Target)
		return Result{Status: StatusInSync, Percent: 100, Phase: PhaseCommitted, Healthy: true, Applied: true}
	}
	if !m.windowClosed(rec) {
		return m.progress(rec, "Checking the new OS: "+problem)
	}
	m.Log.Warn("the new OS failed its checks; rolling back", "os", rec.Target, "problem", problem)
	rec.LastError = "The new OS failed its checks: " + problem
	return m.rollBack(ctx, rec, st)
}

// windowClosed reports whether rec's commit window in this boot has passed.
func (m *Manager) windowClosed(rec Record) bool {
	timeout := rec.CommitTimeout
	if timeout <= 0 {
		timeout = DefaultCommitTimeout
	}
	return m.Uptime()-rec.VerifyStart >= float64(timeout)
}

// rollBack returns from a verifying record to the previous OS. The intent
// (rolling_back without Fallback) is saved first, under the admission lock,
// so the commit gate is never entered again once the engine may point at the
// previous OS; then the previous OS is selected, and only then is the reboot
// asked for. A failed selection or save keeps the intent, and the next cycle
// in this boot resumes it (step, rolling_back).
func (m *Manager) rollBack(ctx context.Context, rec Record, st osengine.State) Result {
	boot := m.BootID()
	if boot == "" {
		return m.progress(rec, rec.LastError+" This boot's id cannot be read; trying again.")
	}
	if rec.Phase != PhaseRollingBack || rec.BootID != boot {
		next, changed := rec, false
		err := Admit(m.Store, func() error {
			disk, err := LoadRecordLocked(m.Store)
			if err != nil {
				return err
			}
			if disk.Phase != rec.Phase || !disk.same(rec.ReleaseID, rec.Revision) {
				next, changed = disk, true
				return nil
			}
			next.BootID, next.Fallback = boot, false
			return m.save(&next, PhaseRollingBack)
		})
		if changed {
			return m.progress(next, "The OS update changed while it was being rolled back.")
		}
		if err != nil {
			return m.progress(rec, rec.LastError+" Saving the rollback failed ("+err.Error()+"); trying again.")
		}
		rec = next
	}
	if _, err := m.call(ctx, osengine.OpRollback, map[string]any{"engine": rec.Engine}); err != nil {
		if !(st.Caps.ExplicitCommit && st.Pending) {
			// No uncommitted trial to abandon (Kairos keeps any OS that booted):
			// a reboot would come back here. Try again next cycle.
			return m.progress(rec, rec.LastError+" Selecting the previous OS failed ("+err.Error()+"); trying again.")
		}
		// An uncommitted trial boot returns to the old slot on reboot anyway.
		m.Log.Warn("engine rollback failed; rebooting without committing", "err", err)
	}
	rec.Fallback = true
	if err := SaveRecord(m.Store, rec); err != nil {
		// The intent is saved: a retry in this boot selects again, which is harmless.
		m.Log.Error("save the selected OS rollback", "err", err)
	}
	res := m.progress(rec, rec.LastError)
	res.Reboot = true
	return res
}

// gate returns why the new OS cannot be committed yet ("" when it can). The
// caller reached the control plane in this cycle, so network, TLS, identity
// and config survived the swap.
func (m *Manager) gate(ctx context.Context, rec Record) string {
	if m.Persistence != nil {
		if err := m.Persistence(); err != nil {
			return err.Error()
		}
	}
	if m.Health == nil || len(rec.PreHealth) == 0 {
		return ""
	}
	now := m.Health(ctx, true)
	var bad []string
	for key, before := range rec.PreHealth {
		// A workload removed since (no longer installed) is not a regression.
		if after, installed := now[key]; installed && before == "healthy" && after != "healthy" {
			bad = append(bad, key)
		}
	}
	if len(bad) == 0 {
		return ""
	}
	sort.Strings(bad)
	return "workloads not healthy again: " + strings.Join(bad, ", ")
}

// bootedOther handles a boot that is not the target: the bootloader (or the
// rollback) returned to the previous OS.
func (m *Manager) bootedOther(ctx context.Context, rec Record, st osengine.State) Result {
	if st.Booted != rec.From {
		return m.failed(&rec, fmt.Sprintf("Expected %s or %s after the reboot, but %s runs.", rec.Target, rec.From, st.Booted))
	}
	msg := rec.LastError
	if rec.Phase == PhaseRebooting || msg == "" {
		msg = fmt.Sprintf("%s did not boot; the device returned to %s.", rec.Target, rec.From)
	}
	if !st.Caps.PersistentRollback {
		// Kairos: a fallback boot lasts one boot. Install the previous image
		// again so the next reboot keeps the old OS; retry while it fails.
		if rec.Previous == "" {
			msg += " The rollback lasts until the next reboot: deploy the previous OS release to keep it."
		} else if note := m.repin(ctx, &rec); note != "" {
			if !rec.Repin {
				rec.Repin, rec.Attempts = true, 0
			}
			if rec.Attempts++; rec.Attempts < maxAttempts {
				rec.LastError = msg
				if err := m.save(&rec, PhaseRollingBack); err != nil {
					m.Log.Error("save the OS rollback", "err", err)
				}
				return m.progress(rec, msg+" "+note+" Trying again.")
			}
			msg += " " + note
		}
	}
	rec.Repin = false
	rec.LastError = msg
	if err := m.save(&rec, PhaseRolledBack); err != nil {
		m.Log.Error("save the rolled back OS update", "err", err)
	}
	if m.RemoveArtifact != nil && rec.ArtifactID != "" {
		m.RemoveArtifact(rec.ArtifactID)
	}
	m.Log.Warn("OS update rolled back", "os", rec.Target, "running", st.Booted)
	return Result{Status: StatusRolledBack, Phase: PhaseRolledBack, Error: msg}
}

// repin re-installs the previous image (no reboot: it already runs). It
// returns a note for the report, "" when it worked.
func (m *Manager) repin(ctx context.Context, rec *Record) string {
	req := map[string]any{"engine": rec.Engine, "oci_ref": rec.Previous}
	if m.PullCredential != nil {
		user, pass, err := m.PullCredential(ctx)
		if err != nil {
			return "No registry credential to re-install the previous OS (" + err.Error() + "); the next reboot may return to " + rec.Target + "."
		}
		req["username"], req["password"] = user, pass
	}
	if _, err := m.call(ctx, osengine.OpInstall, req); err != nil {
		return "Re-installing the previous OS failed (" + err.Error() + "); the next reboot may return to " + rec.Target + "."
	}
	return ""
}

// recoverLost resolves a Lost record (os-update.json was damaged) from the
// engine's state: an uncommitted trial is rolled back to the committed OS
// (the update it belonged to is unknown, so it cannot be verified); with
// nothing pending the device keeps what it runs and the hold ends.
func (m *Manager) recoverLost(ctx context.Context, rec Record, st osengine.State) Result {
	if rec.Phase == PhaseRollingBack {
		switch m.bootOf(rec) {
		case bootUnknown:
			return m.progress(rec, "Waiting to read this boot's id.")
		case bootSame:
			return m.awaitReboot(rec)
		}
	}
	trial := st.Caps.ExplicitCommit && st.Pending
	// Still pending (also after a reboot whose rollback did not take): roll
	// back again, a few times at most.
	if trial && rec.Attempts < lostAttempts {
		rec.Attempts++
		m.Log.Warn("the OS update state was lost during an uncommitted update; rolling back")
		if _, err := m.call(ctx, osengine.OpRollback, map[string]any{"engine": st.Engine}); err != nil {
			m.Log.Warn("engine rollback failed; rebooting without committing", "err", err)
		}
		rec.Engine, rec.BootID, rec.Fallback = st.Engine, m.BootID(), true
		rec.LastError = "The OS update state was damaged during an uncommitted update; returning to the committed OS."
		if err := m.save(&rec, PhaseRollingBack); err != nil {
			// The rollback is armed: reboot anyway; the lost record stays.
			m.Log.Error("save the OS rollback; rebooting anyway", "err", err)
		}
		res := m.progress(rec, rec.LastError)
		res.Reboot = true
		return res
	}
	if trial {
		// No more automatic reboots, but the hold stays (Lost, a busy phase)
		// until the engine has no uncommitted update: apps and agent updates
		// must not land on an unresolved trial.
		msg := fmt.Sprintf("The OS update state was damaged and the device could not return to its committed OS; it runs %s uncommitted. Check the device: roll the OS back or commit it by hand.", st.Booted)
		if rec.Phase != PhaseVerifying || rec.LastError != msg {
			rec.LastError = msg
			if err := m.save(&rec, PhaseVerifying); err != nil {
				m.Log.Error("save the OS update state", "err", err)
			}
		}
		return Result{Status: StatusFailed, Error: msg}
	}
	rec.Lost, rec.Repin = false, false
	return m.failed(&rec, fmt.Sprintf("The OS update state was damaged; the OS engine has no uncommitted update, so the device keeps %s.", st.Booted))
}

// lostAttempts is how many times a Lost record rolls an uncommitted trial back.
const lostAttempts = 3

func (m *Manager) failed(rec *Record, msg string) Result {
	rec.LastError = msg
	if err := m.save(rec, PhaseFailed); err != nil {
		m.Log.Error("save the failed OS update", "err", err)
	}
	m.Log.Warn("OS update failed", "os", rec.Target, "err", msg)
	return Result{Status: StatusFailed, Phase: PhaseFailed, Error: msg}
}

// finished repeats a finished update's result.
func (m *Manager) finished(rec Record) Result {
	switch rec.Phase {
	case PhaseCommitted:
		return Result{Status: StatusInSync, Percent: 100, Phase: PhaseCommitted, Healthy: true, Applied: true}
	case PhaseRolledBack:
		return Result{Status: StatusRolledBack, Phase: PhaseRolledBack, Error: rec.LastError}
	}
	return Result{Status: StatusFailed, Phase: PhaseFailed, Error: rec.LastError}
}

// progress is an "updating" result for an active record.
func (m *Manager) progress(rec Record, msg string) Result {
	percent := map[Phase]int{PhaseDownloading: 5, PhaseInstalling: 60, PhaseRebooting: 90, PhaseVerifying: 95, PhaseRollingBack: 95}[rec.Phase]
	return Result{Status: StatusUpdating, Percent: percent, Phase: rec.Phase, Error: msg}
}
