package platform

import "maps"

// Reasons for readings a host cannot give (capabilities.unsupported).
const (
	ReasonNoTemperature = "No temperature sensor found on this device."
)

// Unsupported returns the hardware features this host cannot report, each
// with a sentence that says why: the board family's known gaps, plus readings
// that found nothing on this machine. An empty map means everything the agent
// reads works here. It never fails: a reading that errors is simply listed.
func (h *Host) Unsupported() map[string]string {
	out := map[string]string{}
	maps.Copy(out, h.Board().Unsupported)
	if _, ok := h.TemperatureC(); !ok {
		out["temperature"] = ReasonNoTemperature
	}
	return out
}
