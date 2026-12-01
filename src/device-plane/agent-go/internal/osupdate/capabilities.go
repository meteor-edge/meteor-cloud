package osupdate

import (
	"meteorcloud/meteorcli/internal/api"
	"meteorcloud/meteorcli/internal/config"
	"meteorcloud/meteorcli/internal/osengine"
	"meteorcloud/meteorcli/internal/state"
)

// Capabilities are capabilities.os for the heartbeat: nil on a stock device.
// They come from the image file and the engine state cached in os-status.json
// (the heartbeat never runs the engine). statfs is platform.Host.Statfs.
func Capabilities(p config.Paths, st *state.Store, statfs func(string) (total, free, avail uint64, ok bool)) *api.OSCapabilities {
	img, err := osengine.LoadImage(p.Root)
	if err != nil || !osengine.Known(img.Engine) {
		return nil
	}
	c := &api.OSCapabilities{Engine: img.Engine, Booted: img.ArtifactName, Version: img.Version, DeviceType: img.Board,
		ExplicitCommit: img.Engine == osengine.Mender, RootMode: RootMode(p.Root)}
	if s, ok := CurrentStatus(p.Root, st); ok && s.Engine == img.Engine {
		c.EngineVersion, c.ActiveSlot, c.Pending, c.ExplicitCommit = s.Version, s.Slot, s.Pending, s.Explicit
		if s.Booted != "" {
			c.Booted = s.Booted
		}
		if s.Device != "" {
			c.DeviceType = s.Device
		}
	}
	if statfs != nil {
		if _, _, avail, ok := statfs(p.ArtifactsDir); ok {
			c.DataFreeBytes = avail
		}
	}
	if r, err := LoadRecord(st); err == nil && r.Phase.Active() {
		c.Phase = string(r.Phase)
	}
	return c
}

// CurrentStatus is the cached engine state when it was read in this boot: a
// state from before a reboot names the other slot, so it is not used.
func CurrentStatus(root string, st *state.Store) (Status, bool) {
	s, ok := LoadStatus(st)
	if !ok || s.BootID == "" || s.BootID != BootID(root) {
		return Status{}, false
	}
	return s, true
}

// DeployKinds adds os_update to kinds when this device can install OS releases.
func DeployKinds(kinds []string, c *api.OSCapabilities) []string {
	if c == nil {
		return kinds
	}
	return append(append([]string(nil), kinds...), Kind)
}
