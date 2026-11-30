package osupdate

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sort"
	"strings"
	"time"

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

// maxDownloadAttempts is how many cycles a failing download is retried
// (resuming each time) before the update fails.
const maxDownloadAttempts = 20

// Caller is the root helper (helper.Client).
type Caller interface {
	Call(ctx context.Context, op string, params, out any) error
}

// Target is the desired os_image item.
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
	// Health returns each installed app workload's health (healthy, unhealthy, ...).
	Health func(ctx context.Context) map[string]string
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
			return m.progress(rec, "Waiting for the OS engine: "+err.Error())
		}
		return Result{Status: StatusFailed, Error: "Cannot read the OS engine state: " + err.Error()}
	}

	if rec.Phase.Active() && !rec.same(t.ReleaseID, t.Revision) {
		if rec.Phase != PhaseDownloading {
			// The swap has begun: finish it before anything else.
			res := m.step(ctx, rec, st)
			if res.Error == "" {
				res.Error = fmt.Sprintf("Finishing the OS update to %s first.", rec.Target)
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
	return m.start(ctx, t, st)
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
		return m.progress(rec, "Waiting for the OS engine: "+err.Error()), true
	}
	return m.step(ctx, rec, st), true
}

// start begins an update to t, or reports it as installed.
func (m *Manager) start(ctx context.Context, t Target, st osengine.State) Result {
	spec := t.Spec
	if st.Booted == spec.ArtifactName && spec.ArtifactName != "" && !st.Pending {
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
		return fail("An earlier OS update is installed but not committed; reboot or roll it back first.")
	case m.AgentUpdatePending != nil && m.AgentUpdatePending():
		return Result{Status: StatusUpdating, Phase: PhaseIdle, Error: "Waiting for the agent update to finish."}
	}
	rec := Record{ReleaseID: t.ReleaseID, Revision: t.Revision, Version: t.Version, Engine: st.Engine,
		Target: spec.ArtifactName, From: st.Booted, CommitTimeout: spec.CommitTimeout}
	if t.Previous != nil {
		rec.Previous = t.Previous.OCIRef()
	}
	first := PhaseDownloading
	switch kind := sourceKind(st.Caps); kind {
	case osengine.SourceFile:
		if t.ArtifactID == "" || len(t.SHA256) != 64 {
			return fail("The release has no OS image file (artifact) with a checksum.")
		}
		rec.ArtifactID, rec.SHA256 = t.ArtifactID, strings.ToLower(t.SHA256)
	case osengine.SourceOCI:
		if rec.OCIRef = spec.OCIRef(); !osengine.ValidOCIRef(rec.OCIRef) {
			return fail("The release has no OS image pinned by digest.")
		}
		first = PhaseInstalling // the engine pulls the image itself
	default:
		return fail("This device's OS engine takes no source this agent knows.")
	}
	if err := m.save(&rec, first); err != nil {
		return Result{Status: StatusFailed, Error: "Cannot save the OS update state: " + err.Error()}
	}
	m.Log.Info("OS update started", "from", rec.From, "to", rec.Target, "engine", rec.Engine)
	return m.step(ctx, rec, st)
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
	for {
		switch rec.Phase {
		case PhaseDownloading:
			err := m.Download(ctx, rec.ArtifactID, rec.SHA256)
			if err != nil {
				if ctx.Err() != nil {
					return m.progress(rec, "The download was interrupted; it resumes next time.")
				}
				if rec.Attempts++; rec.Attempts < maxDownloadAttempts && !permanent(err) {
					_ = SaveRecord(m.Store, rec)
					return m.progress(rec, fmt.Sprintf("Download attempt %d failed (%v); it resumes next time.", rec.Attempts, err))
				}
				return m.failed(&rec, "Download failed: "+err.Error())
			}
			if err := m.save(&rec, PhaseInstalling); err != nil {
				return m.failed(&rec, err.Error())
			}
		case PhaseInstalling:
			return m.install(ctx, rec, st)
		case PhaseRebooting:
			if m.BootID() == rec.BootID {
				return m.awaitReboot(rec)
			}
			if st.Booted != rec.Target {
				return m.bootedOther(ctx, rec, st)
			}
			rec.VerifyStart = m.Uptime()
			if err := m.save(&rec, PhaseVerifying); err != nil {
				return m.failed(&rec, err.Error())
			}
		case PhaseVerifying:
			return m.verify(ctx, rec, st)
		case PhaseRollingBack:
			if m.BootID() == rec.BootID {
				return m.awaitReboot(rec)
			}
			return m.bootedOther(ctx, rec, st)
		default:
			return m.finished(rec)
		}
	}
}

// install writes the inactive slot and asks for the reboot.
func (m *Manager) install(ctx context.Context, rec Record, st osengine.State) Result {
	req := map[string]any{"engine": rec.Engine}
	if rec.OCIRef != "" {
		req["oci_ref"] = rec.OCIRef
		if m.PullCredential != nil {
			user, pass, err := m.PullCredential(ctx)
			if err != nil {
				return m.failed(&rec, "No registry credential for the OS image: "+err.Error())
			}
			req["username"], req["password"] = user, pass
		}
	} else {
		req["artifact_id"], req["sha256"] = rec.ArtifactID, rec.SHA256
	}
	if m.Health != nil {
		rec.PreHealth = m.Health(ctx)
	}
	rec.From = st.Booted
	m.Log.Info("installing the OS image into the inactive slot", "to", rec.Target)
	if _, err := m.call(ctx, osengine.OpInstall, req); err != nil {
		if ctx.Err() != nil {
			// The agent is stopping; the unit may still run. Look again next time.
			return m.progress(rec, "The install was interrupted; it is checked again next time.")
		}
		return m.failed(&rec, "Install failed: "+err.Error())
	}
	rec.BootID = m.BootID()
	if err := m.save(&rec, PhaseRebooting); err != nil {
		return m.failed(&rec, err.Error())
	}
	m.Log.Info("OS image installed; rebooting into it", "to", rec.Target)
	res := m.progress(rec, "")
	res.Reboot = true
	return res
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
	problem := m.gate(ctx, rec)
	if problem == "" {
		if st.Caps.ExplicitCommit && st.Pending {
			if _, err := m.call(ctx, osengine.OpCommit, map[string]any{"engine": rec.Engine}); err != nil {
				problem = "Commit failed: " + err.Error()
			}
		}
	}
	if problem == "" {
		rec.LastError = ""
		if err := m.save(&rec, PhaseCommitted); err != nil {
			m.Log.Error("save the committed OS update", "err", err)
		}
		if m.RemoveArtifact != nil && rec.ArtifactID != "" {
			m.RemoveArtifact(rec.ArtifactID)
		}
		m.Log.Info("OS update committed", "os", rec.Target)
		return Result{Status: StatusInSync, Percent: 100, Phase: PhaseCommitted, Healthy: true, Applied: true}
	}
	now := m.Uptime()
	if now < rec.VerifyStart { // another boot of the same OS
		rec.VerifyStart = now
		_ = m.save(&rec, PhaseVerifying)
	}
	timeout := rec.CommitTimeout
	if timeout <= 0 {
		timeout = DefaultCommitTimeout
	}
	if now-rec.VerifyStart < float64(timeout) {
		return m.progress(rec, "Checking the new OS: "+problem)
	}
	m.Log.Warn("the new OS failed its checks; rolling back", "os", rec.Target, "problem", problem)
	rec.LastError = "The new OS failed its checks: " + problem
	if _, err := m.call(ctx, osengine.OpRollback, map[string]any{"engine": rec.Engine}); err != nil {
		// An uncommitted trial boot returns to the old slot on reboot anyway.
		m.Log.Warn("engine rollback failed; rebooting without committing", "err", err)
	}
	rec.BootID = m.BootID()
	if err := m.save(&rec, PhaseRollingBack); err != nil {
		return m.failed(&rec, err.Error())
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
	now := m.Health(ctx)
	var bad []string
	for key, before := range rec.PreHealth {
		if before == "healthy" && now[key] != "healthy" {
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
		// again so the next reboot keeps the old OS.
		if rec.Previous == "" {
			msg += " The rollback lasts until the next reboot: deploy the previous OS release to keep it."
		} else if res := m.repin(ctx, &rec); res != "" {
			msg += " " + res
		}
	}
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
		if user, pass, err := m.PullCredential(ctx); err == nil {
			req["username"], req["password"] = user, pass
		}
	}
	if _, err := m.call(ctx, osengine.OpInstall, req); err != nil {
		return "Re-installing the previous OS failed (" + err.Error() + "); the next reboot may return to " + rec.Target + "."
	}
	return ""
}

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
