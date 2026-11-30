// Package osupdate is the agent side of A/B OS updates: the persisted state
// machine that takes one os_image release from download to commit or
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
	"errors"
	"io/fs"
	"strings"
	"time"

	"meteorcloud/meteorcli/internal/state"
)

// WorkloadKey is the reserved workload of OS releases: one per device.
const WorkloadKey = "os"

// Kind is the release kind.
const Kind = "os_image"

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
	// VerifyStart is the uptime (seconds) when verification began in this boot.
	VerifyStart   float64 `json:"verify_start_uptime"`
	CommitTimeout int     `json:"commit_timeout_seconds"`
	// PreHealth is each workload's health before the reboot: only a workload
	// that was healthy and no longer is blocks the commit.
	PreHealth map[string]string `json:"pre_health"`
	// Attempts counts failed download cycles.
	Attempts  int    `json:"attempts"`
	LastError string `json:"last_error"`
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

// LoadRecord reads os-update.json; no file is the idle record.
func LoadRecord(st *state.Store) (Record, error) {
	var r Record
	if st == nil {
		return r, nil
	}
	_, err := st.Read(recordFile, &r)
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, state.ErrCorrupt) {
		return Record{}, nil
	}
	return r, err
}

// SaveRecord writes os-update.json.
func SaveRecord(st *state.Store, r Record) error {
	if r.PreHealth == nil {
		r.PreHealth = map[string]string{}
	}
	return st.Write(recordFile, recordVersion, r)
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

// Spec is the os_image part of a release spec (common.json os_image spec).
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
