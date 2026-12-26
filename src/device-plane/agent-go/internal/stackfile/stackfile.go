// Package stackfile reads a developer's Compose file (as `docker compose config
// --format json --no-interpolate` prints it) into the services of a MeteorCloud
// stack, for `meteorcli stack push`. What a stack cannot hold is reported, not
// dropped silently.
package stackfile

import (
	"encoding/json"
	"fmt"
	"math"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Project is a Compose file read for a stack.
type Project struct {
	Name     string
	Services []map[string]any // the stack builder's service fields
	Builds   []Build          // services whose image is built from a build: context
	// References are the ${NAME}s used in environment values: the device fills
	// them from the stack's env or secrets.
	References []string
	// Files are the project's own files and folders that services mount
	// ("nginx/nginx.conf", "html"), relative to dir: the stack ships them.
	Files    []string
	Warnings []string
}

// Build is a service built from source before the push.
type Build struct {
	Service  string
	Image    string // the image Compose tags the build with
	Explicit bool   // the Compose file names the image
}

// The fields of a Compose service the stack builder holds, or reads and ignores.
var handled = map[string]bool{
	"image": true, "build": true, "entrypoint": true, "command": true, "environment": true, "ports": true,
	"expose": true, "volumes": true, "depends_on": true, "restart": true, "healthcheck": true,
	"deploy": true, "mem_limit": true, "cpus": true, "networks": true, "devices": true,
	"network_mode": true, "privileged": true, "shm_size": true,
	"pull_policy": true,
}

var (
	refRe       = regexp.MustCompile(`\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?])([^}]*))?\}`)
	serviceName = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,62}$`)
)

// Read converts the JSON of `docker compose config --no-interpolate`. dir is
// the project's directory: binds of its files become file mounts of the
// stack (Project.Files), which ships them. lookup fills ${VAR}s in image names only (tags often come from the
// environment); everything else keeps its references, so no local secret ends
// up in the stack. Like os.LookupEnv it says whether a variable is set: set
// but empty is not the same as unset for ${VAR-default}.
func Read(data []byte, dir string, lookup Lookup) (Project, error) {
	var doc struct {
		Name     string                     `json:"name"`
		Services map[string]map[string]any  `json:"services"`
		Secrets  map[string]json.RawMessage `json:"secrets"`
		Configs  map[string]json.RawMessage `json:"configs"`
		Volumes  map[string]map[string]any  `json:"volumes"`
	}
	if err := json.Unmarshal(data, &doc); err != nil {
		return Project{}, fmt.Errorf("reading docker compose config: %w", err)
	}
	if len(doc.Services) == 0 {
		return Project{}, fmt.Errorf("the Compose file has no services")
	}
	p := Project{Name: doc.Name}
	if len(doc.Secrets) > 0 || len(doc.Configs) > 0 {
		p.warn("top-level secrets: and configs: are not part of a stack; use stack secrets (--secret NAME) instead")
	}
	p.volumeWarnings(doc.Volumes)
	names := make([]string, 0, len(doc.Services))
	for name := range doc.Services {
		names = append(names, name)
	}
	sort.Strings(names)
	refs := map[string]bool{}
	for _, name := range names {
		svc, err := p.service(name, doc.Services[name], dir, lookup, refs)
		if err != nil {
			return Project{}, fmt.Errorf("service %s: %w", name, err)
		}
		p.Services = append(p.Services, svc)
	}
	for r := range refs {
		p.References = append(p.References, r)
	}
	sort.Strings(p.References)
	return p, nil
}

// volumeWarnings reports what a stack's named volumes leave out: devices make
// each volume themselves, in the stack's Compose project, with the local driver.
func (p *Project) volumeWarnings(volumes map[string]map[string]any) {
	names := make([]string, 0, len(volumes))
	for name := range volumes {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		v := volumes[name]
		var left []string
		if external, _ := v["external"].(bool); external {
			left = append(left, "external")
		} else if custom, _ := v["name"].(string); custom != "" && custom != p.Name+"_"+name {
			left = append(left, "name "+custom)
		}
		for _, key := range []string{"driver", "driver_opts"} {
			if v[key] != nil {
				left = append(left, key)
			}
		}
		if len(left) > 0 {
			p.warn("volume %s: %s left out: devices make it as a volume of the stack's own", name, strings.Join(left, ", "))
		}
	}
}

func (p *Project) warn(format string, args ...any) {
	p.Warnings = append(p.Warnings, fmt.Sprintf(format, args...))
}

func (p *Project) service(name string, raw map[string]any, dir string, lookup Lookup, refs map[string]bool) (map[string]any, error) {
	if !serviceName.MatchString(name) {
		return nil, fmt.Errorf("the name must be lower-case letters, digits, - and _")
	}
	out := map[string]any{"name": name}
	var ignored []string
	if raw["env_file"] != nil {
		p.warn("%s: env_file left out: write the values under environment, or use stack secrets for passwords", name)
	}
	for key := range raw {
		if !handled[key] && key != "env_file" {
			ignored = append(ignored, key)
		}
	}
	if len(ignored) > 0 {
		sort.Strings(ignored)
		p.warn("%s: %s left out (a stack cannot hold it)", name, strings.Join(ignored, ", "))
	}

	image, _ := raw["image"].(string)
	image = expand(image, lookup)
	if strings.Contains(image, "${") {
		return nil, fmt.Errorf("image %q names a variable that is not set", image)
	}
	// What expand does not read ($VAR, ${A:-${B}}) is refused, never half filled in.
	if strings.ContainsAny(image, "$}") {
		return nil, fmt.Errorf("image %q: write variables as ${VAR}, ${VAR:-default} or ${VAR-default}, not nested or without braces", image)
	}
	if raw["build"] != nil {
		b := Build{Service: name, Image: image, Explicit: image != ""}
		if image == "" {
			b.Image = p.Name + "-" + name // what Compose names it
		}
		p.Builds = append(p.Builds, b)
		image = b.Image
	} else if image == "" {
		return nil, fmt.Errorf("it has neither image nor build")
	}
	out["image"] = image

	if entry, err := words(raw["entrypoint"]); err != nil {
		return nil, fmt.Errorf("entrypoint: %w", err)
	} else if entry != nil { // an empty one turns the image's own off
		out["entrypoint"] = entry
	}
	if cmd, err := words(raw["command"]); err != nil {
		return nil, fmt.Errorf("command: %w", err)
	} else if cmd != nil {
		out["command"] = cmd
	}
	env, err := environment(raw["environment"])
	if err != nil {
		return nil, err
	}
	for _, v := range env {
		for _, m := range refRe.FindAllStringSubmatch(v, -1) {
			refs[m[1]] = true
		}
	}
	if len(env) > 0 {
		out["environment"] = env
	}

	ports, expose, err := p.ports(name, raw["ports"])
	if err != nil {
		return nil, err
	}
	if more, err := words(raw["expose"]); err == nil {
		expose = append(expose, more...)
	}
	if len(ports) > 0 {
		out["ports"] = ports
	}
	if len(expose) > 0 {
		out["expose"] = expose
	}

	volumes, files, binds, err := p.volumes(name, dir, raw["volumes"])
	if err != nil {
		return nil, err
	}
	if len(volumes) > 0 {
		out["volumes"] = volumes
	}
	if len(files) > 0 {
		out["files"] = files
	}
	if len(binds) > 0 {
		out["binds"] = binds
	}

	if deps := dependsOn(raw["depends_on"]); len(deps) > 0 {
		out["depends_on"] = deps
	}
	if r, ok := raw["restart"].(string); ok && r != "" {
		if r == "unless-stopped" || r == "always" || r == "no" || strings.HasPrefix(r, "on-failure") {
			policy, retries, _ := strings.Cut(r, ":")
			if retries != "" {
				p.warn("%s: restart %s: the retry limit is left out; it restarts on every failure", name, r)
			}
			out["restart"] = policy
		} else {
			return nil, fmt.Errorf("restart %q is not no, always, on-failure or unless-stopped", r)
		}
	} else {
		out["restart"] = "no" // Compose's own default
	}
	if hc, err := healthcheck(raw["healthcheck"]); err != nil {
		return nil, fmt.Errorf("healthcheck: %w", err)
	} else if hc != nil {
		out["healthcheck"] = hc
	}
	if res, err := resources(raw); err != nil {
		return nil, err
	} else if res != nil {
		out["resources"] = res
	}
	if settings := networkSettings(raw["networks"]); len(settings) > 0 {
		p.warn("%s: %s left out (a stack attaches services to networks by name only)", name, strings.Join(settings, ", "))
	}
	if nets := networks(raw["networks"]); len(nets) > 0 {
		out["networks"] = nets
	}
	if devs, err := devices(raw["devices"]); err != nil {
		return nil, fmt.Errorf("devices: %w", err)
	} else if len(devs) > 0 {
		out["devices"] = devs
	}
	if mode, ok := raw["network_mode"].(string); ok && mode != "" {
		if mode != "host" {
			return nil, fmt.Errorf("network_mode %q: only host is supported", mode)
		}
		out["network_mode"] = "host"
	}
	if priv, _ := raw["privileged"].(bool); priv {
		out["privileged"] = true
	}
	if raw["shm_size"] != nil {
		bytes, err := memory(raw["shm_size"])
		if err != nil {
			return nil, fmt.Errorf("shm_size: %w", err)
		}
		if bytes > 0 {
			out["shm_size_mb"] = max(1, bytes/(1<<20))
		}
	}
	return out, nil
}

// Lookup returns a variable's value and whether it is set, as os.LookupEnv.
type Lookup func(name string) (string, bool)

// expand fills ${VAR}, ${VAR-default}, ${VAR:-default}, ${VAR?err} and
// ${VAR:?err} from lookup, as Compose does: with a colon an empty value counts
// as unset, without one only an unset variable does. An unset ${VAR} and a
// failed ${VAR?err} stay as written, for the caller to refuse.
func expand(s string, lookup Lookup) string {
	return refRe.ReplaceAllStringFunc(s, func(m string) string {
		parts := refRe.FindStringSubmatch(m)
		v, set := lookup(parts[1])
		missing := !set || (strings.HasPrefix(parts[2], ":") && v == "")
		switch {
		case !missing:
			return v
		case strings.HasSuffix(parts[2], "-"):
			return parts[3]
		}
		return m
	})
}

func words(v any) ([]string, error) {
	switch t := v.(type) {
	case nil:
		return nil, nil
	case string:
		return strings.Fields(t), nil
	case []any:
		out := make([]string, 0, len(t))
		for _, item := range t {
			out = append(out, scalar(item))
		}
		return out, nil
	}
	return nil, fmt.Errorf("unexpected %T", v)
}

func scalar(v any) string {
	switch t := v.(type) {
	case string:
		return t
	case float64:
		if t == math.Trunc(t) {
			return strconv.FormatInt(int64(t), 10)
		}
		return strconv.FormatFloat(t, 'f', -1, 64)
	case bool:
		return strconv.FormatBool(t)
	case nil:
		return ""
	}
	return fmt.Sprint(v)
}

func environment(v any) (map[string]string, error) {
	out := map[string]string{}
	switch t := v.(type) {
	case nil:
	case map[string]any:
		for k, val := range t {
			if val == nil {
				// "- NAME" takes the value from the developer's shell: never shipped.
				out[k] = "${" + k + "}"
				continue
			}
			out[k] = scalar(val)
		}
	case []any:
		for _, item := range t {
			k, val, ok := strings.Cut(scalar(item), "=")
			if !ok {
				val = "${" + k + "}"
			}
			out[k] = val
		}
	default:
		return nil, fmt.Errorf("environment: unexpected %T", v)
	}
	return out, nil
}

func (p *Project) ports(service string, v any) (ports, expose []string, err error) {
	list, _ := v.([]any)
	for _, item := range list {
		switch t := item.(type) {
		case string:
			ports = append(ports, t)
		case map[string]any:
			target := scalar(t["target"])
			published := scalar(t["published"])
			proto := scalar(t["protocol"])
			if target == "" {
				return nil, nil, fmt.Errorf("a port without target")
			}
			if published == "" {
				p.warn("%s: port %s has no host port; it is only exposed to the stack's other services", service, target)
				expose = append(expose, target)
				continue
			}
			entry := published + ":" + target
			if ip := scalar(t["host_ip"]); ip != "" {
				entry = ip + ":" + entry
			}
			if proto != "" && proto != "tcp" {
				entry += "/" + proto
			}
			ports = append(ports, entry)
		}
	}
	return ports, expose, nil
}

func (p *Project) volumes(service, dir string, v any) (volumes, files, binds []string, err error) {
	list, _ := v.([]any)
	cwd := filepath.Clean(dir)
	for _, item := range list {
		m, ok := item.(map[string]any)
		if !ok {
			return nil, nil, nil, fmt.Errorf("volumes: unexpected %T (expected docker compose config output)", item)
		}
		source, target := scalar(m["source"]), scalar(m["target"])
		ro, _ := m["read_only"].(bool)
		suffix := ""
		if ro {
			suffix = ":ro"
		}
		switch scalar(m["type"]) {
		case "volume":
			if source == "" {
				p.warn("%s: anonymous volume %s left out; give it a name to keep its data", service, target)
				continue
			}
			volumes = append(volumes, source+":"+target+suffix)
		case "bind":
			if source != "" {
				source = filepath.Clean(source) // so "<project>/../x" is not taken for a project file
			}
			if dir != "" && source == cwd {
				return nil, nil, nil, fmt.Errorf("%s is the whole project folder; mount the files or folders services need (./config:/etc/app)", source)
			}
			if dir != "" && strings.HasPrefix(source, cwd+string(filepath.Separator)) {
				// A file of the project: shipped with the stack, mounted from its copy on the device.
				rel := filepath.ToSlash(source[len(cwd)+1:])
				if !ro {
					p.warn("%s: ./%s is mounted read-only on devices (each version replaces it); keep data the service writes in a named volume", service, rel)
				}
				files = append(files, "./"+rel+":"+target+":ro")
				if !slices.Contains(p.Files, rel) {
					p.Files = append(p.Files, rel)
				}
				continue
			}
			binds = append(binds, filepath.ToSlash(source)+":"+target+suffix)
		case "tmpfs":
			p.warn("%s: tmpfs %s left out", service, target)
		default:
			p.warn("%s: volume %s of type %s left out", service, target, scalar(m["type"]))
		}
	}
	return volumes, files, binds, nil
}

func dependsOn(v any) map[string]string {
	out := map[string]string{}
	switch t := v.(type) {
	case map[string]any:
		for name, cfg := range t {
			cond := "service_started"
			if m, ok := cfg.(map[string]any); ok {
				if c := scalar(m["condition"]); c != "" {
					cond = c
				}
			}
			out[name] = cond
		}
	case []any:
		for _, item := range t {
			out[scalar(item)] = "service_started"
		}
	}
	return out
}

func seconds(v any) (int, error) {
	s := scalar(v)
	if s == "" {
		return 0, nil
	}
	if n, err := strconv.Atoi(s); err == nil {
		return n, nil
	}
	d, err := time.ParseDuration(s)
	if err != nil {
		return 0, fmt.Errorf("%q is not a duration such as 10s", s)
	}
	if d > 0 && d < time.Second {
		return 1, nil
	}
	return int(d / time.Second), nil
}

func healthcheck(v any) (map[string]any, error) {
	m, ok := v.(map[string]any)
	if !ok || len(m) == 0 {
		return nil, nil
	}
	if disable, _ := m["disable"].(bool); disable {
		return map[string]any{"test": []string{"NONE"}}, nil
	}
	var test []string
	switch t := m["test"].(type) {
	case string:
		test = []string{"CMD-SHELL", t}
	case []any:
		for _, item := range t {
			test = append(test, scalar(item))
		}
	case nil:
		return nil, nil
	}
	out := map[string]any{"test": test}
	for from, to := range map[string]string{
		"interval": "interval_seconds", "timeout": "timeout_seconds", "start_period": "start_period_seconds",
	} {
		n, err := seconds(m[from])
		if err != nil {
			return nil, fmt.Errorf("%s: %w", from, err)
		}
		if n > 0 {
			out[to] = n
		}
	}
	if r := scalar(m["retries"]); r != "" && r != "0" {
		n, err := strconv.Atoi(r)
		if err != nil {
			return nil, fmt.Errorf("retries %q", r)
		}
		out["retries"] = n
	}
	return out, nil
}

// memory reads bytes ("268435456", 268435456) or a size ("256m", "1g").
func memory(v any) (int64, error) {
	s := strings.ToLower(strings.TrimSpace(scalar(v)))
	if s == "" || s == "0" {
		return 0, nil
	}
	mult := int64(1)
	for suffix, m := range map[string]int64{"k": 1 << 10, "m": 1 << 20, "g": 1 << 30} {
		for _, form := range []string{suffix + "b", suffix} {
			if strings.HasSuffix(s, form) {
				s, mult = strings.TrimSuffix(s, form), m
			}
		}
	}
	s = strings.TrimSuffix(s, "b")
	f, err := strconv.ParseFloat(s, 64)
	if err != nil || f < 0 {
		return 0, fmt.Errorf("memory %q is not a size such as 256m", scalar(v))
	}
	return int64(f * float64(mult)), nil
}

func resources(raw map[string]any) (map[string]any, error) {
	mem, cpus := raw["mem_limit"], raw["cpus"]
	if deploy, ok := raw["deploy"].(map[string]any); ok {
		if res, ok := deploy["resources"].(map[string]any); ok {
			if lim, ok := res["limits"].(map[string]any); ok {
				if lim["memory"] != nil {
					mem = lim["memory"]
				}
				if lim["cpus"] != nil {
					cpus = lim["cpus"]
				}
			}
		}
	}
	out := map[string]any{}
	bytes, err := memory(mem)
	if err != nil {
		return nil, err
	}
	if bytes > 0 {
		mb := bytes / (1 << 20)
		if mb < 16 {
			mb = 16
		}
		out["memory_mb"] = mb
	}
	if c := scalar(cpus); c != "" && c != "0" {
		f, err := strconv.ParseFloat(c, 64)
		if err != nil || f <= 0 {
			return nil, fmt.Errorf("cpus %q is not a number such as 0.5", c)
		}
		out["cpu_millis"] = int(math.Round(f * 1000))
	}
	if len(out) == 0 {
		return nil, nil
	}
	return out, nil
}

// networkSettings lists what a service sets on its networks beyond joining
// them ("networks.backend.aliases"); Compose writes null when there is nothing.
func networkSettings(v any) []string {
	m, _ := v.(map[string]any)
	var out []string
	for name, settings := range m {
		attach, _ := settings.(map[string]any)
		for key := range attach {
			out = append(out, "networks."+name+"."+key)
		}
	}
	sort.Strings(out)
	return out
}

func networks(v any) []string {
	var out []string
	switch t := v.(type) {
	case map[string]any:
		for name := range t {
			if name != "default" {
				out = append(out, name)
			}
		}
	case []any:
		for _, item := range t {
			if name := scalar(item); name != "default" {
				out = append(out, name)
			}
		}
	}
	sort.Strings(out)
	return out
}

func devices(v any) ([]string, error) {
	list, _ := v.([]any)
	var out []string
	for _, item := range list {
		switch t := item.(type) {
		case string:
			out = append(out, t)
		case map[string]any:
			source, target, perms := scalar(t["source"]), scalar(t["target"]), scalar(t["permissions"])
			entry := source
			if (target != "" && target != source) || (perms != "" && perms != "rwm") {
				if target == "" {
					target = source
				}
				entry += ":" + target
				if perms != "" && perms != "rwm" {
					entry += ":" + perms
				}
			}
			out = append(out, entry)
		default:
			return nil, fmt.Errorf("unexpected %T", item)
		}
	}
	return out, nil
}
