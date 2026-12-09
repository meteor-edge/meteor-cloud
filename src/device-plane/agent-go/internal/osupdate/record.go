// Package osupdate is the agent side of A/B OS updates: the persisted state
// machine that takes one os_update deploy from download to commit or
// rollback, across the reboot. The engine itself (internal/osengine) runs as
// root through the helper's os.* operations; this package never runs it.
//
//	idle ─► downloading ─► installing ─► rebooting ─► verifying ─► committed
//	                │             │            │            └─► rolling_back ─► rolled_back
//	                └────────────►└──► failed  └──(bootloader returned)────────► rolled_back
//
// Every step is saved before it is taken, so an agent restart or a power cut
// resumes where it stopped. The guard (Guard, a root oneshot at boot) rolls
// back when the agent never confirms the new OS. See docs/fleet/os-updates.md.
package osupdate

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"meteorcloud/meteorcli/internal/state"
)

// WorkloadKey is the reserved workload of OS releases: one per device.
const WorkloadKey = "os"

// Kind is the release kind.
const Kind = "os_update"

// Files in the agent's state directory.
const (
	recordFile    = "os-update.json"
	recordVersion = 1
	statusFile    = "os-status.json"
	statusVersion = 1
)

// Phase is where an OS update stands.
type Phase string

// Phases. The agent applies no app changes while one of busyPhases runs.
const (
	PhaseIdle        Phase = ""
	PhaseDownloading Phase = "downloading"
	PhaseInstalling  Phase = "installing"
	PhaseRebooting   Phase = "rebooting"
	PhaseVerifying   Phase = "verifying"
	PhaseRollingBack Phase = "rolling_back"
	PhaseCommitted   Phase = "committed"
	PhaseRolledBack  Phase = "rolled_back"
	PhaseFailed      Phase = "failed"
)

// Active reports whether p is a step in progress (not idle, not finished).
func (p Phase) Active() bool {
	switch p {
	case PhaseDownloading, PhaseInstalling, PhaseRebooting, PhaseVerifying, PhaseRollingBack:
		return true
	}
	return false
}

// Busy reports whether p holds app deploys and agent self-updates back.
func (p Phase) Busy() bool { return p.Active() && p != PhaseDownloading }

// Record is os-update.json: one OS update, from its start to its end. No
// omitempty: the state store keeps keys a newer writer added.
type Record struct {
	ReleaseID string `json:"release_id"`
	Revision  int    `json:"revision"`
	Version   string `json:"release_version"`
	Engine    string `json:"engine"`
	// Target is the release's artifact_name; From is what ran before.
	Target string `json:"target"`
	From   string `json:"from"`
	// The source: a downloaded file (Mender), or an image ref (Kairos).
	ArtifactID string `json:"artifact_id"`
	SHA256     string `json:"sha256"`
	OCIRef     string `json:"oci_ref"`
	// Previous is the image ref of the release that ran before (Kairos makes
	// a rollback permanent by installing it again); "" when unknown.
	Previous string `json:"previous_oci_ref"`

	Phase Phase     `json:"phase"`
	Since time.Time `json:"since"`
	// BootID is the boot in which the reboot (or the rollback reboot) was asked for.
	BootID string `json:"boot_id"`
	// VerifyStart is the uptime (seconds) when verification began in the boot
	// VerifyBootID; another boot restarts the commit window.
	VerifyStart   float64 `json:"verify_start_uptime"`
	VerifyBootID  string  `json:"verify_boot_id"`
	CommitTimeout int     `json:"commit_timeout_seconds"`
	// PreHealth is each workload's health before the reboot: only a workload
	// that was healthy and no longer is blocks the commit.
	PreHealth map[string]string `json:"pre_health"`
	// Baseline: PreHealth was taken (before the engine acted).
	Baseline bool `json:"baseline_taken"`
	// Attempts counts failed tries of the current step (download, registry
	// credential, Kairos re-pin); it restarts at each step.
	Attempts  int    `json:"attempts"`
	LastError string `json:"last_error"`
	// Repin: Kairos fell back to the previous OS, which still has to be
	// installed again before the rollback lasts past the next reboot.
	Repin bool `json:"repin"`
	// Fallback: in rolling_back, the previous OS is selected for the next
	// boot. A rolling_back record without it holds the intent only (saved
	// before the engine is changed): the selection is retried in the same
	// boot before any reboot.
	Fallback bool `json:"fallback_selected"`
	// Lost: os-update.json was damaged. What the swap was is unknown, so the
	// update holds apps and agent updates back until the engine's own state
	// resolves it (Manager.recoverLost).
	Lost bool `json:"lost"`
}

// same reports whether r is the update of release/revision.
func (r Record) same(release string, revision int) bool {
	return r.ReleaseID == release && r.Revision == revision
}

// Status is os-status.json: the engine's last answer, for the heartbeat.
type Status struct {
	BootID    string    `json:"boot_id"`
	CheckedAt time.Time `json:"checked_at"`
	Engine    string    `json:"engine"`
	Version   string    `json:"engine_version"`
	Device    string    `json:"device_type"`
	Booted    string    `json:"booted"`
	Slot      string    `json:"active_slot"`
	Pending   bool      `json:"pending"`
	Explicit  bool      `json:"explicit_commit"`
	Error     string    `json:"error"`
}

// LoadRecord reads os-update.json; no file is the idle record. A damaged
// file is replaced in place (an atomic rename, so no reader ever sees it
// missing) by a Lost record, which is busy: an unreadable record must never
// read as idle while a swap may be unresolved. The damaged bytes are kept in
// os-update.json.damaged. When even that cannot be written, the damaged file
// stays and the error makes Busy true.
//
// The repair takes the admission lock and reads the file again inside it, so
// it never replaces a record that another step repaired or saved meanwhile.
// A caller that already holds the lock uses LoadRecordLocked.
func LoadRecord(st *state.Store) (Record, error) { return loadRecord(st, false, nil) }

// LoadRecordLocked is LoadRecord for a caller inside Admit.
func LoadRecordLocked(st *state.Store) (Record, error) { return loadRecord(st, true, nil) }

// loadRecord reads the record; own (the root guard's) gives a repaired file
// to the agent before it is published.
func loadRecord(st *state.Store, locked bool, own func(string) error) (Record, error) {
	if st == nil {
		return Record{}, nil
	}
	path := filepath.Join(st.Dir(), recordFile)
	read := func() (Record, bool, error) {
		raw, err := os.ReadFile(path)
		switch {
		case errors.Is(err, fs.ErrNotExist):
			return Record{}, true, nil
		case err != nil:
			return Record{}, true, fmt.Errorf("state %s: %w", recordFile, err)
		case !recordParses(raw):
			return Record{}, false, nil
		}
		// Decode the bytes just checked: reading the file again could see
		// another state (the store also moves a file it cannot read aside,
		// which would read as idle next time).
		var r Record
		if err := json.Unmarshal(raw, &r); err != nil {
			return Record{}, true, fmt.Errorf("state %s: %w", recordFile, err)
		}
		return r, true, nil
	}
	r, ok, err := read()
	if ok {
		return r, err
	}
	repair := func() error {
		if r, ok, err = read(); ok {
			return err
		}
		if raw, rerr := os.ReadFile(path); rerr == nil {
			_ = os.WriteFile(path+".damaged", raw, 0o600)
		}
		lost := Record{Phase: PhaseVerifying, Since: time.Now().UTC(), Lost: true,
			LastError: "The OS update state file was damaged; recovering from the OS engine's state."}
		if werr := saveRecord(st, lost, own); werr != nil {
			return fmt.Errorf("state %s is damaged (and could not keep a recovery record: %v): %w", recordFile, werr, state.ErrCorrupt)
		}
		r = lost
		return nil
	}
	if locked {
		err = repair()
	} else {
		err = Admit(st, repair)
	}
	if err != nil {
		return Record{}, err
	}
	return r, nil
}

// recordParses reports whether raw is a record the store can read: a JSON
// object (not null) with a non-negative integer version (as state.Store.Read
// checks).
func recordParses(raw []byte) bool {
	if trimmed := bytes.TrimSpace(raw); len(trimmed) == 0 || trimmed[0] != '{' {
		return false
	}
	var head struct {
		Version json.Number `json:"version"`
		Record
	}
	if err := json.Unmarshal(raw, &head); err != nil {
		return false
	}
	if head.Version == "" {
		return true
	}
	n, err := head.Version.Int64()
	return err == nil && n >= 0
}

// SaveRecord writes os-update.json.
func SaveRecord(st *state.Store, r Record) error { return saveRecord(st, r, nil) }

// saveRecord writes os-update.json; own runs on the new file before it is
// published.
func saveRecord(st *state.Store, r Record, own func(string) error) error {
	if r.PreHealth == nil {
		r.PreHealth = map[string]string{}
	}
	return st.WriteAs(recordFile, recordVersion, r, own)
}

// LoadStatus reads os-status.json.
func LoadStatus(st *state.Store) (Status, bool) {
	var s Status
	if st == nil {
		return s, false
	}
	if _, err := st.Read(statusFile, &s); err != nil {
		return Status{}, false
	}
	return s, true
}

func saveStatus(st *state.Store, s Status) error { return st.Write(statusFile, statusVersion, s) }

// Busy reports whether an OS update holds app deploys and agent updates back.
// An unreadable record counts as busy: better wait than swap under an install.
func Busy(st *state.Store) bool {
	r, err := LoadRecord(st)
	return err != nil || r.Phase.Busy()
}

// BusyLocked is Busy for a caller inside Admit.
func BusyLocked(st *state.Store) bool {
	r, err := LoadRecordLocked(st)
	return err != nil || r.Phase.Busy()
}

// Spec is the os_update part of a deploy spec (common.json os_update spec).
type Spec struct {
	Engine        string
	ArtifactName  string
	CommitTimeout int
	// Kairos: the registry image pinned by digest.
	Image       string
	ImageDigest string
}

// DefaultCommitTimeout is the health gate budget when the spec gives none.
const DefaultCommitTimeout = 600

// SpecFrom reads the fields this package uses from a release spec.
func SpecFrom(m map[string]any) Spec {
	str := func(k string) string { s, _ := m[k].(string); return strings.TrimSpace(s) }
	s := Spec{Engine: str("engine"), ArtifactName: str("artifact_name"), Image: str("image"), ImageDigest: str("image_digest")}
	switch v := m["commit_timeout_seconds"].(type) {
	case float64:
		s.CommitTimeout = int(v)
	case int:
		s.CommitTimeout = v
	case interface{ Int64() (int64, error) }:
		if n, err := v.Int64(); err == nil {
			s.CommitTimeout = int(n)
		}
	}
	if s.CommitTimeout <= 0 {
		s.CommitTimeout = DefaultCommitTimeout
	}
	return s
}

// OCIRef is the spec's image as registry/repository@sha256:digest ("" when
// it names none): the tag goes, the digest pins it.
func (s Spec) OCIRef() string {
	if s.Image == "" || s.ImageDigest == "" {
		return ""
	}
	repo := s.Image
	if i := strings.Index(repo, "@"); i >= 0 {
		repo = repo[:i]
	}
	if slash, colon := strings.LastIndex(repo, "/"), strings.LastIndex(repo, ":"); colon > slash {
		repo = repo[:colon]
	}
	return repo + "@" + s.ImageDigest
}

// admitFile is the lock file shared by the two admissions that must exclude
// each other: an OS update entering its swap (installing) and an agent
// self-update starting (agent-update.json). Each checks the other's state and
// records its own while holding the lock, so both cannot pass.
const admitFile = "os-admission.lock"

// admitMu serializes callers in this process; the file lock covers others.
var admitMu sync.Mutex

// Admit runs fn while holding the admission lock in st's directory.
func Admit(st *state.Store, fn func() error) error {
	admitMu.Lock()
	defer admitMu.Unlock()
	if st == nil {
		return fn()
	}
	// Read-only is enough for flock, and 0644 lets the agent open a lock
	// file the root guard created first.
	f, err := os.OpenFile(filepath.Join(st.Dir(), admitFile), os.O_RDONLY|os.O_CREATE, 0o644)
	if err != nil {
		return fmt.Errorf("admission lock: %w", err)
	}
	defer f.Close()
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX); err != nil {
		return fmt.Errorf("admission lock: %w", err)
	}
	defer func() { _ = syscall.Flock(int(f.Fd()), syscall.LOCK_UN) }()
	return fn()
}
