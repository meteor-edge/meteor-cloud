// Package deploy is the module that installs the software the control plane
// wants on this device (contracts/device-agent-v1.md, "Desired software").
// After every heartbeat (and on an MQTT sync_desired) it lists the desired
// items, refuses any whose signature does not verify, downloads artifacts
// (checking their SHA-256), applies them through a runtime (systemd, docker,
// docker_compose) that works through the root helper, waits for the release's
// health check and rolls back to the previous release when it fails. Results
// go into the outbox; the heartbeat carries them. It runs in its own
// goroutine, so a slow pull never delays a heartbeat.
package deploy

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"meteorcloud/meteorcli/internal/agent"
	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/bus"
	"meteorcloud/meteorcli/internal/credstore"
	"meteorcloud/meteorcli/internal/deploy/runtime"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/signing"
	"meteorcloud/meteorcli/internal/state"
	wl "meteorcloud/meteorcli/internal/workload"
)

// name is the module's id.
const name = "deploy"

// Timeouts around runtime calls. A helper call without a deadline would be cut
// after a minute, too short for an image pull.
const (
	applyTimeout = 16 * time.Minute // the helper allows 15 for docker run / compose up
	checkTimeout = 45 * time.Second
)

// A workload that comes up with its Docker health check still starting is
// checked again every startingPoll, for at most startingWatch, instead of at
// the next heartbeat: its app address opens only once the server knows it is
// healthy.
const (
	startingPoll  = 3 * time.Second
	startingWatch = 3 * time.Minute
)

// Module reconciles desired software.
type Module struct {
	// Helper replaces the root helper (tests). nil means Deps.Helper.
	Helper runtime.Caller

	d        agent.Deps
	runtimes map[string]runtime.Runtime
	kinds    map[string]kind
	applied  appliedState
	images   images
	helper   runtime.Caller
	stops    wl.Stops
	probe    func(ctx context.Context, url string) string
	clock    clock
	// events remembers the last event per workload, so a refusal repeated
	// every cycle is announced once.
	events map[string]string
	// osImage: this is an A/B device (os-image.json), so OS releases apply.
	osImage bool
	// osImageErr: os-image.json exists but cannot be read.
	osImageErr error
	// health is the health last reported per workload: a change is sent at
	// once, not with the next heartbeat.
	health map[string]string
	// starting holds, per workload installed while still starting, when
	// checking it every startingPoll ends.
	starting map[string]time.Time
	// cleanedAt is when free space was last made on a nearly full disk.
	cleanedAt time.Time
}

// Name implements agent.Module.
func (m *Module) Name() string { return name }

// Critical implements agent.Module: a broken deploy never takes the device offline.
func (m *Module) Critical() bool { return false }

// Run implements agent.Module: reconcile each time the heartbeat says so.
func (m *Module) Run(ctx context.Context, d agent.Deps) error {
	waiting := d.Signals.Subscribe(agent.Is(agent.WorkWaiting{Kind: "software"}))
	defer waiting.Close()
	m.setup(d)
	if err := m.helper.Call(ctx, "storage.cap_journal", nil, nil); err != nil {
		d.Log.Warn("could not cap the size of the system journal", "err", err)
	}
	d.Health.Set(name, agent.StateRunning, nil)
	for {
		d.Health.Tick(name)
		var recheck <-chan time.Time
		var timer *time.Timer
		if len(m.starting) > 0 {
			timer = time.NewTimer(startingPoll)
			recheck = timer.C
		}
		select {
		case <-ctx.Done():
			return nil
		case <-waiting.C():
			waiting.Take()
			m.reconcile(ctx)
		case <-recheck:
			m.reconcile(ctx)
		}
		if timer != nil {
			timer.Stop()
		}
	}
}

func (m *Module) setup(d agent.Deps) {
	m.d = d
	h := m.Helper
	if h == nil {
		if d.Helper != nil {
			h = d.Helper
		} else {
			h = noHelper{}
		}
	}
	m.helper = h
	m.stops = wl.Stops{Store: d.State}
	m.kinds = kinds
	m.runtimes = map[string]runtime.Runtime{}
	for k, spec := range kinds {
		m.runtimes[k] = spec.make(h, d.Paths)
	}
	m.applied = appliedState{store: d.State}
	m.images = images{store: d.State, helper: h, log: d.Log}
	if m.probe == nil {
		m.probe = httpProbe
	}
	if m.clock == nil {
		m.clock = realClock{}
	}
	m.events = map[string]string{}
	_, err := osengine.LoadImage(d.Paths.Root)
	m.osImage = err == nil
	if err != nil && !errors.Is(err, osengine.ErrNoImage) {
		// The image file is there but unreadable: no OS release can start,
		// but a swap already in progress still holds app deploys back.
		m.osImageErr = err
		d.Log.Error("cannot read the A/B OS image file", "err", err)
	}
	m.health = map[string]string{}
	m.starting = map[string]time.Time{}
}

// reconcile runs one cycle and keeps its reports in the outbox.
func (m *Module) reconcile(ctx context.Context) {
	d := m.d
	token, err := d.Identity.Token()
	if err != nil {
		return // not enrolled or refused: identity deals with it
	}
	applied, err := m.applied.load()
	if err != nil {
		d.Log.Error("read applied software; trying again next cycle", "err", err)
		return
	}
	c := &cycle{r: m, token: token, applied: applied, tools: m.tools(ctx), recorded: map[string]bool{},
		creds: creds{store: credstore.Store{Root: d.Paths.AppCredentialsDir()}}}
	if id := d.Identity.DeviceID(); id != "" {
		c.verifier = &signing.Verifier{
			Store: d.State, DeviceID: id, Fingerprint: signing.CredentialFingerprint(token), Log: d.Log, Stop: api.IsAuth,
			Fetch: func(ctx context.Context) ([]signing.Key, error) { return m.signingKeys(ctx, token) },
			Hold: func(save func(string) error) error {
				return d.Identity.WhileToken(func(current string) error {
					if current == "" {
						return save("")
					}
					return save(signing.CredentialFingerprint(current))
				})
			},
		}
	}
	if m.osImage {
		// capabilities.os comes from what the engine said in this boot.
		c.osManager(nil).RefreshIfStale(ctx)
	}
	m.keepRoom(ctx)
	reports, attempts := c.run(ctx)
	m.record(ctx, token, attempts, reports...)
	for _, r := range reports {
		key, _ := r["workload_key"].(string)
		c.recorded[key] = true
	}
	for key := range m.starting {
		if !c.recorded[key] {
			delete(m.starting, key)
		}
	}
	if c.reboot {
		// The OS update installed the new slot (or rolled back): boot it.
		d.Log.Info("rebooting for the OS update")
		if err := m.helper.Call(ctx, "power.reboot", struct{}{}, nil); err != nil {
			d.Log.Error("reboot for the OS update failed; asking again later", "err", err)
		}
	}
}

// record keeps reports in the outbox, and sends the outcomes of install
// attempts and health changes at once.
func (m *Module) record(ctx context.Context, token string, attempts map[string]bool, reports ...report) {
	d := m.d
	var now []report
	var ids []string
	changed := false
	for _, r := range reports {
		key, _ := r["workload_key"].(string)
		kept, err := d.Outbox.Put(state.KindSoftwareReport, key, r)
		if err != nil {
			d.Log.Error("keep software report", "workload", key, "err", err)
		}
		if attempts[key] {
			m.event(ctx, r)
			changed = true
		}
		if attempts[key] || m.healthChanged(key, r) {
			now = append(now, r)
			if err == nil {
				ids = append(ids, kept.ID)
			}
		}
		m.health[key] = r.health()
		m.watchStarting(key, r, attempts[key])
	}
	m.sendNow(ctx, token, now, ids)
	if changed {
		d.Signals.Publish(agent.WorkloadsChanged{})
	}
}

// healthChanged reports whether an installed workload's health differs from
// the health last reported for it (unknown after an agent start: no change).
func (m *Module) healthChanged(key string, r report) bool {
	prev, ok := m.health[key]
	return ok && r.status() == statusInSync && prev != r.health()
}

// watchStarting keeps checking a workload installed while its health check
// was still starting, until it is healthy or unhealthy or startingWatch ends.
func (m *Module) watchStarting(key string, r report, attempted bool) {
	if r.status() != statusInSync || r.health() != runtime.Unknown {
		delete(m.starting, key)
		return
	}
	now := m.clock.Now()
	if attempted {
		m.starting[key] = now.Add(startingWatch)
	} else if until, ok := m.starting[key]; ok && !now.Before(until) {
		delete(m.starting, key)
	}
}

// sendNow sends the outcome of install attempts and health changes at once,
// in a heartbeat that carries only software_report (as the Python agent
// reported in the same cycle), instead of waiting up to a heartbeat interval.
// The outbox keeps them until the server accepted them; reports that only
// repeat the state wait for the heartbeat.
func (m *Module) sendNow(ctx context.Context, token string, outcomes []report, ids []string) {
	if len(outcomes) == 0 {
		return
	}
	body, err := jsonRaw(outcomes...)
	if err != nil {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, progressTimeout)
	defer cancel()
	_, err = m.d.API.Heartbeat(ctx, token, api.HeartbeatRequest{SoftwareReport: body})
	switch {
	case api.IsAuth(err):
		m.d.Identity.AuthFailed(token)
	case err != nil:
		m.d.Log.Warn("could not send deploy results now; the next heartbeat carries them", "err", err)
	default:
		if err := m.d.Outbox.Ack(ids...); err != nil {
			m.d.Log.Error("remove sent software reports", "err", err)
		}
	}
}

func (m *Module) tools(ctx context.Context) map[string]bool {
	t := m.d.Host.Tools(ctx)
	out := map[string]bool{}
	for k, spec := range m.kinds {
		out[k] = spec.installed(t)
	}
	return out
}

func (m *Module) signingKeys(ctx context.Context, token string) ([]signing.Key, error) {
	keys, err := m.d.API.SigningKeys(ctx, token)
	if api.StatusOf(err) == 404 {
		return nil, signing.ErrNotSigning
	}
	if err != nil {
		return nil, err
	}
	out := make([]signing.Key, 0, len(keys))
	for _, k := range keys {
		sk := signing.Key{KeyID: k.KeyID, PublicKey: k.PublicKey}
		if k.EndorsedBy != nil {
			sk.EndorsedBy = *k.EndorsedBy
		}
		if k.Endorsement != nil {
			sk.Endorsement = *k.Endorsement
		}
		out = append(out, sk)
	}
	return out, nil
}

// event announces the outcome of an install attempt on devices/{id}/events
// (type deploy.in_sync, deploy.failed or deploy.rolled_back), once per change.
// Best effort: without a broker connection it is skipped.
func (m *Module) event(ctx context.Context, r report) {
	key, _ := r["workload_key"].(string)
	ev := map[string]any{
		"type": "deploy." + r.status(), "timestamp": bus.Timestamp(time.Now()), "workload_key": key,
		"health": r.health(),
	}
	if v, ok := r["installed_version"]; ok {
		ev["artifact_version"] = v
	}
	if e := r.lastError(); e != "" {
		ev["error"] = e
	}
	seen := r.status() + "|" + runtime.Stringify(r["installed_deployment_id"]) + "|" + r.lastError()
	if m.events[key] == seen {
		return
	}
	m.events[key] = seen
	if err := m.d.Bus.PublishJSON(ctx, "events", ev, false); err != nil {
		m.d.Log.Debug("deploy event not sent", "workload", key, "err", err)
	}
}

// jsonRaw encodes reports for a heartbeat body.
func jsonRaw(reports ...report) ([]json.RawMessage, error) {
	out := make([]json.RawMessage, 0, len(reports))
	for _, r := range reports {
		b, err := json.Marshal(r)
		if err != nil {
			return nil, err
		}
		out = append(out, b)
	}
	return out, nil
}

// noHelper answers every call when the agent has no helper client.
type noHelper struct{}

func (noHelper) Call(context.Context, string, any, any) error {
	return runtime.Failf("the root helper is not available (is meteorcli-helper.socket installed?)")
}
