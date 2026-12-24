package deploy

import (
	"errors"
	"fmt"

	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/deploy/runtime"
)

// Software report states (common.json#/$defs/software_report_item).
const (
	statusInSync     = "in_sync"
	statusUpdating   = "updating"
	statusFailed     = "failed"
	statusRolledBack = "rolled_back"
)

// Phases of an install (common.json#/$defs/software_report_item, phase).
const (
	phaseDownloading = "downloading" // the artifact
	phaseInstalling  = "installing"  // docker pulls the images and starts the containers
	phaseVerifying   = "verifying"   // the health gate watches it
)

// maxError bounds last_error, as the Python agent did (the API takes 2000).
const maxError = 500

// report is one software_report item. It is a map because which keys are
// present matters: in_sync sends last_error null to clear an old error, a
// failure sends no installed Deploy.
type report map[string]any

func (r report) status() string { s, _ := r["sync_status"].(string); return s }
func (r report) health() string { s, _ := r["health"].(string); return s }
func (r report) lastError() string {
	s, _ := r["last_error"].(string)
	return s
}

func short(msg string) string {
	if len(msg) > maxError {
		return msg[:maxError]
	}
	return msg
}

// nullable is msg, or JSON null when it is empty.
func nullable(msg string) any {
	if msg == "" {
		return nil
	}
	return short(msg)
}

func failed(key, msg string) report {
	return report{
		"workload_key": key, "sync_status": statusFailed, "progress_percent": 0,
		"health": runtime.Unhealthy, "last_error": short(msg),
	}
}

// endedByUninstall says an uninstall on this device ended revision (or a newer
// one) of the workload, so it was not installed. It carries the revision, so
// the server drops it when it is about an order it already replaced, and its
// health is unknown, so it does not mark an uninstalling workload unhealthy.
// applied_revision is the uninstall's revision, for a server whose count is
// behind the device's.
func endedByUninstall(key string, revision, ended int) report {
	return report{
		"workload_key": key, "sync_status": statusFailed, "progress_percent": 0, "health": runtime.Unknown,
		"revision": revision, "applied_revision": ended,
		"last_error": fmt.Sprintf("Not installed: revision %d is not newer than an uninstall that already ran on "+
			"this device. Deploy it again to install it.", revision),
	}
}

// updating says where an install is (software_report_item.phase). health says
// whether a workload that is still being watched answers. The revision lets the
// server ignore an install that was cancelled or replaced meanwhile.
func updating(it item, percent int, phase, health string) report {
	rep := report{"workload_key": it.key(), "sync_status": statusUpdating, "progress_percent": percent, "phase": phase, "health": health}
	if _, revision, ok := it.identity(); ok {
		rep["revision"] = revision
	}
	return rep
}

// inSync says the item is installed. health is healthy, unhealthy or unknown.
func inSync(it item, health, problem string) report {
	return report{
		"workload_key": it.key(), "installed_deployment_id": it["deployment_id"], "installed_version": it["artifact_version"],
		"sync_status": statusInSync, "progress_percent": 100, "health": health, "last_error": nullable(problem),
	}
}

// inSyncFrom is inSync from a runtime health; nil when the workload is missing
// (the caller installs it again).
func inSyncFrom(it item, h runtime.Health) report {
	switch h.Status {
	case runtime.Missing:
		return nil
	case runtime.Healthy:
		return inSync(it, runtime.Healthy, h.Problem)
	case runtime.Unknown:
		return inSync(it, runtime.Unknown, h.Problem)
	}
	return inSync(it, runtime.Unhealthy, h.Problem)
}

// rolledBack says the previous version runs again because it failed.
func rolledBack(it, previous item, health, reason string) report {
	version := previous.version()
	if version == "" {
		version, _, _ = previous.identity()
	}
	return report{
		"workload_key": it.key(), "installed_deployment_id": previous["deployment_id"],
		"installed_version": previous["artifact_version"], "sync_status": statusRolledBack, "progress_percent": 100,
		"health": health, "last_error": short(fmt.Sprintf("Rolled back to %s: %s", version, reason)),
	}
}

// message is the text of err for the console: the server's message for an API
// error, the text itself otherwise.
func message(err error) string {
	var e *api.Error
	if errors.As(err, &e) {
		return e.Message
	}
	return err.Error()
}
