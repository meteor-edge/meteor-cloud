package helper

import (
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// volumeRe is a named volume, its mount point and an optional ":ro". A name
// cannot contain "/", so a path on the device never matches.
var volumeRe = regexp.MustCompile(`^([a-zA-Z0-9][a-zA-Z0-9_.-]{0,191}):(/[^:\s]+)(:ro)?$`)

// deviceRe is a host device, its path in the container and its permissions,
// as the server checks them (StackService.devices).
var deviceRe = regexp.MustCompile(`^/dev/[A-Za-z0-9._/-]+(:/dev/[A-Za-z0-9._/-]+)?(:[rwm]{1,3})?$`)

// bindRe is a path on the device and its mount point. The host side starts
// with "/", so a named volume never matches.
var bindRe = regexp.MustCompile(`^(/[^:\s]*):(/[^:\s]+)(:ro|:rw)?$`)

const (
	maxVolumes   = 20
	maxDevices   = 20
	maxBinds     = 20
	maxMemoryMB  = 4 << 20
	minMemoryMB  = 16 // Docker refuses less than 6 MB
	maxCPUMillis = 256_000
	minCPUMillis = 50
)

// validateOptions checks the volumes and limits of a docker.run.
func (r *DockerRunRequest) validateOptions() error {
	if len(r.Volumes) > maxVolumes || len(r.Devices) > maxDevices || len(r.Binds) > maxBinds {
		return badRequest("too many volumes, devices or host paths")
	}
	targets := map[string]bool{}
	for _, v := range r.Volumes {
		m := volumeRe.FindStringSubmatch(v)
		// The app's own volumes only: another app's data stays out of reach.
		if m == nil || !strings.HasPrefix(m[1], r.Name+"-") {
			return badRequest("%q is not a volume of %s", v, r.Name)
		}
		target, err := mountPoint(m[2])
		if err != nil {
			return err
		}
		if target == "/dev" || strings.HasPrefix(target, "/dev/") {
			return badRequest("a volume cannot be mounted at %q; host devices are devices", m[2])
		}
		if targets[target] {
			return badRequest("two mounts at %q", target)
		}
		targets[target] = true
	}
	for _, d := range r.Devices {
		if !deviceRe.MatchString(d) || slices.Contains(strings.Split(d, "/"), "..") {
			return badRequest("%q is not /dev/name or /dev/name:/dev/name[:rwm]", d)
		}
	}
	for _, b := range r.Binds {
		m := bindRe.FindStringSubmatch(b)
		// "." and ".." parts are refused: "/./" or "/a/.." would be the whole file system.
		if m == nil || slices.Contains(strings.Split(m[1], "/"), "..") || slices.Contains(strings.Split(m[1], "/"), ".") {
			return badRequest("%q is not /path/on/device:/path/in/container", b)
		}
		if strings.TrimRight(m[1], "/") == "" {
			return badRequest("the device's whole file system cannot be mounted")
		}
		target, err := mountPoint(m[2])
		if err != nil {
			return err
		}
		if targets[target] {
			return badRequest("two mounts at %q", target)
		}
		targets[target] = true
	}
	for _, h := range r.ExtraHosts {
		if h != "data-api:host-gateway" {
			return badRequest("%q is not an allowed extra host", h)
		}
	}
	if r.MemoryMB != 0 && (r.MemoryMB < minMemoryMB || r.MemoryMB > maxMemoryMB) {
		return badRequest("memory_mb must be %d to %d", minMemoryMB, maxMemoryMB)
	}
	if r.CPUMillis != 0 && (r.CPUMillis < minCPUMillis || r.CPUMillis > maxCPUMillis) {
		return badRequest("cpu_millis must be %d to %d", minCPUMillis, maxCPUMillis)
	}
	return nil
}

// mountPoint is a container path without its trailing "/", refused when it
// is "/", has an empty, "." or ".." part, or is /run or under /run/secrets.
func mountPoint(path string) (string, error) {
	target := strings.TrimRight(path, "/")
	for _, part := range strings.Split(strings.TrimPrefix(target, "/"), "/") {
		if part == "" || part == "." || part == ".." {
			return "", badRequest("%q is not a mount point", path)
		}
	}
	if target == "/run" || strings.HasPrefix(target, "/run/secrets") {
		return "", badRequest("nothing can be mounted at %q", path)
	}
	return target, nil
}

// optionArgs are the docker run flags for the volumes, host access and limits.
func (r *DockerRunRequest) optionArgs() []string {
	var args []string
	for _, v := range r.Volumes {
		args = append(args, "-v", v)
	}
	for _, b := range r.Binds {
		args = append(args, "-v", b)
	}
	for _, d := range r.Devices {
		args = append(args, "--device", d)
	}
	if r.Privileged {
		args = append(args, "--privileged")
	}
	if r.MemoryMB > 0 {
		args = append(args, "--memory", strconv.Itoa(r.MemoryMB)+"m")
	}
	if r.CPUMillis > 0 {
		args = append(args, "--cpus", strconv.FormatFloat(float64(r.CPUMillis)/1000, 'f', -1, 64))
	}
	for _, h := range r.ExtraHosts {
		args = append(args, "--add-host", h)
	}
	return args
}
