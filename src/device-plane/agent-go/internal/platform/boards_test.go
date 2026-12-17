package platform

import (
	"context"
	"maps"
	"testing"
)

// Boards the agent is not tested on in hardware still give every reading they
// can, never panic, and say what they cannot give (capabilities.unsupported).
func TestBoardFamiliesAndUnsupported(t *testing.T) {
	tests := []struct {
		name   string
		host   func(t *testing.T) *Host
		family string
		temp   float64 // 0: no temperature
		want   map[string]string
	}{
		{
			name: "raspberry pi 5",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model":   "Raspberry Pi 5 Model B Rev 1.0\x00",
					"/sys/class/thermal/thermal_zone0/type": "cpu-thermal\n",
					"/sys/class/thermal/thermal_zone0/temp": "48000\n",
				})
			},
			family: FamilyRaspberryPi, temp: 48, want: map[string]string{},
		},
		{
			name: "jetson orin nano (JetPack 6)",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model":   "NVIDIA Jetson Orin Nano Developer Kit\x00",
					"/sys/class/thermal/thermal_zone0/type": "gpu-thermal\n",
					"/sys/class/thermal/thermal_zone0/temp": "70000\n",
					"/sys/class/thermal/thermal_zone1/type": "cpu-thermal\n",
					"/sys/class/thermal/thermal_zone1/temp": "52500\n",
				})
			},
			family: FamilyJetson, temp: 52.5, want: map[string]string{"gpu": "GPU readings are not supported yet."},
		},
		{
			name: "jetson nano (JetPack 4 zone names)",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model":   "NVIDIA Jetson Nano Developer Kit\x00",
					"/sys/class/thermal/thermal_zone0/type": "AO-therm\n",
					"/sys/class/thermal/thermal_zone0/temp": "30000\n",
					"/sys/class/thermal/thermal_zone1/type": "CPU-therm\n",
					"/sys/class/thermal/thermal_zone1/temp": "41000\n",
				})
			},
			family: FamilyJetson, temp: 41, want: map[string]string{"gpu": "GPU readings are not supported yet."},
		},
		{
			name: "beaglebone black (no thermal zone)",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model": "TI AM335x BeagleBone Black\x00",
					"/proc/cpuinfo":                       "processor : 0\nmodel name : ARMv7 Processor rev 2 (v7l)\n",
				})
			},
			family: FamilyBeagleBoard, want: map[string]string{"temperature": ReasonNoTemperature},
		},
		{
			name: "beagleplay",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model":   "BeagleBoard.org BeaglePlay\x00",
					"/sys/class/thermal/thermal_zone0/type": "main0-thermal\n",
					"/sys/class/thermal/thermal_zone0/temp": "39000\n",
				})
			},
			family: FamilyBeagleBoard, temp: 39, want: map[string]string{},
		},
		{
			name: "x86 virtual machine (no sensors)",
			host: func(t *testing.T) *Host {
				return pcHost(t, map[string]string{
					"/sys/class/dmi/id/product_name": "Standard PC (Q35 + ICH9, 2009)",
					"/proc/cpuinfo":                  "processor : 0\nmodel name : QEMU Virtual CPU version 2.5+\n",
				})
			},
			family: FamilyX86, want: map[string]string{"temperature": ReasonNoTemperature},
		},
		{
			name: "unknown arm board",
			host: func(t *testing.T) *Host {
				return fakeHost(t, map[string]string{
					"/sys/firmware/devicetree/base/model":   "Radxa ROCK 5B\x00",
					"/sys/class/thermal/thermal_zone0/type": "soc-thermal\n",
					"/sys/class/thermal/thermal_zone0/temp": "45000\n",
				})
			},
			family: FamilyOther, temp: 45, want: map[string]string{},
		},
		{
			name:   "empty root",
			host:   func(t *testing.T) *Host { return fakeHost(t, nil) },
			family: FamilyOther, want: map[string]string{"temperature": ReasonNoTemperature},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			h := tt.host(t)
			if got := h.Board().Name; got != tt.family {
				t.Errorf("family = %s, want %s", got, tt.family)
			}
			temp, ok := h.TemperatureC()
			if ok != (tt.temp != 0) || temp != tt.temp {
				t.Errorf("temperature = %v %v, want %v", temp, ok, tt.temp)
			}
			if got := h.Unsupported(); !maps.Equal(got, tt.want) {
				t.Errorf("unsupported = %v, want %v", got, tt.want)
			}
			// Every other reading is best effort and must not panic.
			_, _ = h.OSRelease()
			_, _ = h.CPU()
			_ = h.HardwareModel()
			_ = h.SerialNumber()
			_ = h.MACAddresses()
			_ = h.MemoryMB()
			_, _ = h.LoadAverage()
			_, _ = h.Uptime()
			_, _, _ = h.NetworkBytes()
			_, _ = h.WifiSignalDBm()
			_ = h.Tools(context.Background())
		})
	}
}

// The family table and Unsupported never hand out the board's own map.
func TestUnsupportedIsACopy(t *testing.T) {
	h := fakeHost(t, map[string]string{"/sys/firmware/devicetree/base/model": "NVIDIA Jetson AGX Orin Developer Kit\x00"})
	h.Unsupported()["gpu"] = "changed"
	if h.Board().Unsupported["gpu"] == "changed" {
		t.Error("Unsupported returned the board table's map")
	}
}
