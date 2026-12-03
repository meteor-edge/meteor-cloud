package helper

import (
	"reflect"
	"slices"
	"testing"
)

func TestRunOptions(t *testing.T) {
	r := DockerRunRequest{Name: "web", Volumes: []string{"web-data:/data:ro"}, MemoryMB: 256, CPUMillis: 1500}
	if err := r.validateOptions(); err != nil {
		t.Fatal(err)
	}
	want := []string{"-v", "web-data:/data:ro", "--memory", "256m", "--cpus", "1.5"}
	if got := r.optionArgs(); !reflect.DeepEqual(got, want) {
		t.Errorf("args %v", got)
	}
	for _, v := range []string{
		"/etc:/host", "web-data", "other-data:/data", "web-data:data", "web-data:/data:rw", "web-data:/data:ro,z",
		"web-a/../b:/data", "web-data:/../etc", "web-data:/", "web-data:/run", "web-data:/run/secrets/x", "--privileged",
	} {
		bad := DockerRunRequest{Name: "web", Volumes: []string{v}}
		if bad.validateOptions() == nil {
			t.Errorf("%q was accepted", v)
		}
	}
	for _, bad := range []DockerRunRequest{{MemoryMB: 1}, {MemoryMB: -1}, {CPUMillis: 1}, {CPUMillis: 1 << 30}} {
		if bad.validateOptions() == nil {
			t.Errorf("%+v was accepted", bad)
		}
	}
}

func TestHostAccessOptions(t *testing.T) {
	r := DockerRunRequest{Name: "meter-reader", Volumes: []string{"meter-reader-data:/var/lib/app"},
		Devices: []string{"/dev/video0", "/dev/ttyUSB0:/dev/ttyACM0:rw"}, Binds: []string{"/run/udev:/run/udev:ro"},
		Privileged: true}
	if err := r.validateOptions(); err != nil {
		t.Fatal(err)
	}
	want := []string{"-v", "meter-reader-data:/var/lib/app", "-v", "/run/udev:/run/udev:ro",
		"--device", "/dev/video0", "--device", "/dev/ttyUSB0:/dev/ttyACM0:rw", "--privileged"}
	if got := r.optionArgs(); !reflect.DeepEqual(got, want) {
		t.Errorf("args %v", got)
	}
	if got := (&DockerRunRequest{Name: "web"}).optionArgs(); slices.Contains(got, "--privileged") {
		t.Errorf("args %v", got)
	}
	for name, bad := range map[string]DockerRunRequest{
		"device name":             {Devices: []string{"video0"}},
		"device as option":        {Devices: []string{"--privileged"}},
		"device out of /dev":      {Devices: []string{"/dev/../etc/shadow"}},
		"device permissions":      {Devices: []string{"/dev/video0:/dev/video0:rwx"}},
		"whole file system":       {Binds: []string{"/:/host"}},
		"whole file system //":    {Binds: []string{"//:/host"}},
		"whole file system /./":   {Binds: []string{"/./:/host"}},
		"whole file system /a/..": {Binds: []string{"/run/..:/host"}},
		"bind at /run":            {Binds: []string{"/run/udev:/run"}},
		"bind at /run/secrets":    {Binds: []string{"/opt/a:/run/secrets/meteorcloud-token"}},
		"bind at /":               {Binds: []string{"/opt/a:/"}},
		"bind with ..":            {Binds: []string{"/opt/../etc:/etc2"}},
		"named volume as bind":    {Binds: []string{"web-data:/data"}},
		"bind as named volume":    {Volumes: []string{"/run/udev:/run/udev"}},
		"volume as the camera":    {Volumes: []string{"web-video0:/dev/video0"}},
		"volume and bind at /x":   {Volumes: []string{"web-data:/x"}, Binds: []string{"/opt/x:/x"}},
		"too many devices":        {Devices: slices.Repeat([]string{"/dev/video0"}, maxDevices+1)},
	} {
		bad.Name = "web"
		if bad.validateOptions() == nil {
			t.Errorf("%s: %+v was accepted", name, bad)
		}
	}
}
