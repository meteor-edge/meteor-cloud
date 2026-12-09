package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	goruntime "runtime"
	"slices"
	"sort"
	"strings"
	"text/tabwriter"
	"time"

	"meteorcloud/meteorcli/internal/registry"
	"meteorcloud/meteorcli/internal/stackfile"
)

// composeFiles are the names `docker compose` looks for, in its order.
var composeFiles = []string{"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}

// dockerOutput runs the docker CLI and returns what it prints (replaced by
// tests). environ is the environment it runs with; nil means this process's.
var dockerOutput = func(ctx context.Context, env *Env, environ []string, args ...string) ([]byte, error) {
	path, err := exec.LookPath("docker")
	if err != nil {
		return nil, errors.New("docker is not installed")
	}
	var stderr bytes.Buffer
	cmd := exec.CommandContext(ctx, path, args...)
	cmd.Env = environ
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		if msg := strings.TrimSpace(stderr.String()); msg != "" {
			return nil, fmt.Errorf("docker %s: %s", strings.Join(args[:min(2, len(args))], " "), msg)
		}
		return nil, fmt.Errorf("docker %s failed", strings.Join(args[:min(2, len(args))], " "))
	}
	return out, nil
}

// stackAPI reaches the control plane's stack endpoints (replaced by tests).
var stackAPI = func(ctx context.Context, a registry.Account) (stackClient, error) {
	return registry.NewStacks(ctx, a)
}

type stackClient interface {
	List(ctx context.Context) ([]registry.Stack, error)
	Get(ctx context.Context, name string) (registry.Stack, error)
	Push(ctx context.Context, save registry.StackSave) (registry.StackSaved, error)
}

// now is replaced by tests.
var now = time.Now

// lookupEnv reads the developer's shell (replaced by tests).
var lookupEnv = os.LookupEnv

type multi []string

func (m *multi) String() string     { return strings.Join(*m, ",") }
func (m *multi) Set(v string) error { *m = append(*m, v); return nil }

// runStack is `meteorcli stack build|push|ls|get`.
func runStack(ctx context.Context, env *Env, args []string) int {
	if len(args) == 0 {
		fmt.Fprintln(env.Stderr, "Usage: meteorcli stack build|push|ls|get ...   (meteorcli stack push -h for its options)")
		return 2
	}
	switch args[0] {
	case "build":
		return runStackBuild(ctx, env, args[1:])
	case "push":
		return runStackPush(ctx, env, args[1:])
	case "ls", "list":
		return runStackList(ctx, env, args[1:])
	case "get":
		return runStackGet(ctx, env, args[1:])
	}
	fmt.Fprintf(env.Stderr, "Unknown stack command %q: use build, push, ls or get.\n", args[0])
	return 2
}

// runStackBuild is `meteorcli stack build`: build the Compose file's build:
// services for the devices' platforms, without pushing or saving anything,
// to check that they build. One platform is loaded into local Docker.
func runStackBuild(ctx context.Context, env *Env, args []string) int {
	var file, platform, builder string
	fl := newFlags(env, "stack build", "[-f compose.yaml] [--platform linux/arm64,linux/amd64] [SERVICE ...]")
	fl.StringVar(&file, "f", "", "Compose file (default: compose.yaml, docker-compose.yml, ... in this directory).")
	fl.StringVar(&platform, "platform", "", "Platforms to build for, comma-separated (default: "+defaultPlatforms+": 64-bit Raspberry Pi and PCs). With one platform the images are loaded into local Docker.")
	fl.StringVar(&builder, "builder", "", "buildx builder to use (default: "+builderName+", made the first time).")
	// Service names may follow the flags, so parseFlags (no arguments) is not used.
	if err := fl.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return 0
		}
		return 2
	}
	platforms, err := platformList(platform)
	if err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 2
	}
	found, err := findComposeFile(file)
	if err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 1
	}
	if found == "" {
		fmt.Fprintln(env.Stderr, "no Compose file here: give one with -f")
		return 1
	}
	p, config, err := readProject(ctx, env, found)
	if err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 1
	}
	var names []string
	for _, b := range p.Builds {
		if fl.NArg() == 0 || slices.Contains(fl.Args(), b.Service) {
			names = append(names, b.Service)
		}
	}
	for _, want := range fl.Args() {
		if !slices.ContainsFunc(p.Builds, func(b stackfile.Build) bool { return b.Service == want }) {
			fmt.Fprintf(env.Stderr, "%s is not a service with build: in %s\n", want, found)
			return 1
		}
	}
	if len(names) == 0 {
		fmt.Fprintln(env.Stdout, "Nothing to build: no service has build:. Its images are pulled as they are.")
		return 0
	}
	if builder, err = ensureBuilder(ctx, env, builder, ""); err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 1
	}
	bakeFile, err := writeBakeFile(config)
	if err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 1
	}
	defer os.Remove(bakeFile)
	// The output is set per target, not with --load: that is added to an
	// x-bake output of the file, which could push. Several platforms only
	// check that they build: Docker holds one platform of an image.
	output := "type=cacheonly"
	if len(platforms) == 1 {
		output = "type=docker"
	}
	bake := []string{"buildx", "bake", "-f", bakeFile, "--builder", builder}
	for _, name := range names {
		bake = append(bake, "--set", name+".platform="+strings.Join(platforms, ","), "--set", name+".output="+output)
	}
	fmt.Fprintf(env.Stdout, "Building %s for %s\n", strings.Join(names, ", "), strings.Join(platforms, ", "))
	if err := docker(ctx, env, append(bake, names...)...); err != nil {
		fmt.Fprintln(env.Stderr, buildFailed(err, platforms))
		return 1
	}
	if len(platforms) == 1 {
		fmt.Fprintf(env.Stdout, "Built for %s and loaded into Docker. meteorcli stack push builds and pushes them.\n", platforms[0])
	} else {
		fmt.Fprintf(env.Stdout, "Built for %s. Docker keeps one platform locally only: use --platform to load one, or meteorcli stack push to push them all.\n", strings.Join(platforms, ", "))
	}
	return 0
}

type pushOptions struct {
	file, name, version, host, tag, description string
	platform, builder                           string
	sets, secrets, deviceTypes                  multi
	noBuild, dryRun                             bool
}

func runStackPush(ctx context.Context, env *Env, args []string) int {
	var o pushOptions
	fl := newFlags(env, "stack push", "[-f compose.yaml] [--name NAME] [--set SERVICE=IMAGE] ...")
	fl.StringVar(&o.file, "f", "", "Compose file (default: compose.yaml, docker-compose.yml, ... in this directory).")
	fl.StringVar(&o.name, "name", "", "Stack name (default: the Compose project name).")
	fl.StringVar(&o.version, "version", "", "Version to save (default: the next whole number).")
	fl.StringVar(&o.host, "registry", "", "Registry to use (default: the newest sign-in).")
	fl.StringVar(&o.tag, "tag", "", "Tag for built images whose Compose image has none (default: the time, such as 20261201-2215).")
	fl.StringVar(&o.description, "description", "", "Description of this version.")
	fl.Var(&o.sets, "set", "SERVICE=IMAGE, or SERVICE=:TAG for a new tag of its image (repeatable).")
	fl.Var(&o.secrets, "secret", "NAME of a ${NAME} whose value each deploy gives, encrypted (repeatable).")
	fl.Var(&o.deviceTypes, "device-type", "ID of a device type the stack is for (repeatable; default: the last version's).")
	fl.StringVar(&o.platform, "platform", "", "Platforms to build for, comma-separated (default: "+defaultPlatforms+": 64-bit Raspberry Pi and PCs).")
	fl.StringVar(&o.builder, "builder", "", "buildx builder to use (default: "+builderName+", made the first time).")
	fl.BoolVar(&o.noBuild, "no-build", false, "Do not build or push services with build: (their images must be pushed already).")
	fl.BoolVar(&o.dryRun, "dry-run", false, "Print the stack read from the Compose file, offline: settings a saved version would pass on (env, secrets, device types) are not looked up. Builds, pushes and saves nothing.")
	if code, done := parseFlags(fl, args); done {
		return code
	}
	if fl.NArg() != 0 {
		fl.Usage()
		return 2
	}
	if _, err := platformList(o.platform); err != nil {
		fmt.Fprintln(env.Stderr, err)
		return 2
	}
	d, err := signedInDocker(env, o.host)
	if err != nil {
		return failRegistry(env, err)
	}
	var api stackClient
	if !o.dryRun {
		if api, err = stackAPI(ctx, d.Account); err != nil {
			return failRegistry(env, err)
		}
	}
	save, err := buildStack(ctx, env, d, api, o)
	if err != nil {
		return failRegistry(env, err)
	}
	if o.dryRun {
		out, _ := json.MarshalIndent(save, "", "  ")
		fmt.Fprintln(env.Stdout, string(out))
		return 0
	}
	saved, err := api.Push(ctx, save)
	if err != nil {
		return failRegistry(env, err)
	}
	for _, w := range saved.Warnings {
		fmt.Fprintf(env.Stderr, "warning: %s\n", w.Message)
	}
	fmt.Fprintf(env.Stdout, "Saved stack %s version %s (%d services). Deploy it from the console or roll it out to a group.\n",
		saved.Artifact.Name, saved.Artifact.Version, len(save.Services))
	return 0
}

// buildStack reads the Compose file (or the last version, for --set alone),
// builds and pushes what it builds, and returns the stack to save. api is nil
// for a dry run, which reads nothing from the server.
func buildStack(ctx context.Context, env *Env, d registry.Docker, api stackClient, o pushOptions) (registry.StackSave, error) {
	file, err := findComposeFile(o.file)
	if err != nil {
		return registry.StackSave{}, err
	}
	var services []map[string]any
	var references []string
	var files []registry.StackFile
	name := o.name
	var latest *registry.Stack
	getLatest := func() error {
		if api == nil || name == "" {
			return nil
		}
		s, err := api.Get(ctx, name)
		if errors.Is(err, registry.ErrNoStack) {
			return nil
		}
		if err != nil {
			return err
		}
		latest = &s
		return nil
	}

	project := ""
	if file != "" {
		p, config, err := readProject(ctx, env, file)
		if err != nil {
			return registry.StackSave{}, err
		}
		for _, w := range p.Warnings {
			fmt.Fprintf(env.Stderr, "warning: %s\n", w)
		}
		if name == "" {
			name = p.Name
		}
		if name == "" {
			return registry.StackSave{}, errors.New("give the stack a --name (the Compose file has no project name)")
		}
		project, services, references = p.Name, p.Services, p.References
		if len(p.Files) > 0 {
			dir, err := filepath.Abs(filepath.Dir(file))
			if err != nil {
				return registry.StackSave{}, err
			}
			if files, err = stackFiles(dir, p.Files); err != nil {
				return registry.StackSave{}, err
			}
		}
		if err := getLatest(); err != nil {
			return registry.StackSave{}, err
		}
		// Before anything is built or pushed: a wrong --set must not leave a push behind.
		if err := checkSets(services, o.sets); err != nil {
			return registry.StackSave{}, err
		}
		if len(p.Builds) > 0 && !o.noBuild {
			for _, b := range p.Builds {
				for _, set := range o.sets {
					if name, _, _ := strings.Cut(set, "="); name == b.Service {
						return registry.StackSave{}, fmt.Errorf("--set %q: %s is built and pushed by this command; use --tag for its tag, or --no-build to point it at another image", set, name)
					}
				}
			}
			if err := buildAndPush(ctx, env, d, config, p.Builds, services, o); err != nil {
				return registry.StackSave{}, err
			}
		}
	} else {
		if len(o.sets) == 0 || name == "" {
			return registry.StackSave{}, errors.New("no Compose file here: give one with -f, or --name and --set to change images of a saved stack")
		}
		if o.dryRun {
			return registry.StackSave{}, errors.New("--dry-run needs a Compose file")
		}
		if err := getLatest(); err != nil {
			return registry.StackSave{}, err
		}
		if latest == nil {
			return registry.StackSave{}, fmt.Errorf("there is no stack named %s", name)
		}
		services = servicesOf(latest.Spec)
		// The new version ships the same files, copied on the server.
		if files = keptFiles(latest.Spec); len(files) > 0 {
			if latest.ID == "" {
				return registry.StackSave{}, fmt.Errorf("the server did not say which version of %s has its files", name)
			}
		}
	}
	if err := applySets(services, o.sets); err != nil {
		return registry.StackSave{}, err
	}

	save := registry.StackSave{Name: name, Version: o.version, Services: services, Files: files}
	if file == "" && len(files) > 0 {
		save.FilesFrom = latest.ID
	}
	if o.description != "" {
		save.Description = &o.description
	}
	secrets := map[string]bool{}
	for _, s := range o.secrets {
		secrets[s] = true
	}
	if latest != nil {
		// A new version keeps the stack's settings, so devices update the same Compose project.
		save.ProjectName, _ = latest.Spec["project_name"].(string)
		save.Env = stringMap(latest.Spec["env"])
		if hc, ok := latest.Spec["health_check"].(map[string]any); ok {
			save.HealthCheck = hc
		}
		for _, s := range stringList(latest.Spec["secret_env"]) {
			secrets[s] = true
		}
		save.DeviceTypeIDs = latest.DeviceTypeIDs
	} else if project != "" {
		save.ProjectName = project
	}
	if len(o.deviceTypes) > 0 {
		save.DeviceTypeIDs = o.deviceTypes
	}
	for s := range secrets {
		save.SecretEnv = append(save.SecretEnv, s)
	}
	sort.Strings(save.SecretEnv)
	for _, ref := range references {
		if _, inEnv := save.Env[ref]; !inEnv && !secrets[ref] {
			fmt.Fprintf(env.Stderr, "warning: ${%s} is neither a stack secret (--secret %s) nor stack env; it is empty on devices\n", ref, ref)
		}
	}
	return save, nil
}

// readProject reads a Compose file for stack build and push. It also returns
// what bake builds from: the services with build:, with only build and image.
func readProject(ctx context.Context, env *Env, file string) (stackfile.Project, []byte, error) {
	dir, err := filepath.Abs(filepath.Dir(file))
	if err != nil {
		return stackfile.Project{}, nil, err
	}
	dotenv, err := readDotenv(filepath.Join(dir, ".env"))
	if err != nil {
		return stackfile.Project{}, nil, err
	}
	// Compose reads the file without the developer's variables (no .env, a
	// cleaned environment): "- DB_PASSWORD" must stay a reference, never
	// become the local value. Image names are filled in below, from the
	// shell and then .env, as Compose does when it builds.
	environ := configEnviron(os.Environ(), dotenv)
	// --no-env-resolution: a service's env_file stays a file, its values are not
	// read into environment (and so never shipped). Without the flag, some Compose
	// versions do read them, so an older Compose is refused rather than trusted.
	config := func(environ []string) ([]byte, error) {
		out, err := dockerOutput(ctx, env, environ,
			"compose", "--env-file", os.DevNull, "-f", file, "config", "--format", "json", "--no-interpolate", "--no-env-resolution")
		if err != nil && strings.Contains(err.Error(), "unknown flag: --no-env-resolution") {
			return nil, errors.New("this Docker Compose is too old to read the file without its env_file values: update Docker Compose")
		}
		return out, err
	}
	out, err := config(environ)
	if err != nil {
		return stackfile.Project{}, nil, err
	}
	// As Compose: a variable set in the shell wins, even when empty; then .env.
	lookup := func(name string) (string, bool) {
		if v, ok := lookupEnv(name); ok {
			return v, true
		}
		v, ok := dotenv[name]
		return v, ok
	}
	p, err := stackfile.Read(out, dir, lookup)
	if err != nil {
		return stackfile.Project{}, nil, fmt.Errorf("%s: %w", file, err)
	}
	bake, err := bakeInput(out)
	if err != nil {
		return stackfile.Project{}, nil, fmt.Errorf("%s: %w", file, err)
	}
	probe := func(environ []string) (map[string]map[string]string, error) {
		out, err := config(environ)
		if err != nil {
			return nil, err
		}
		return serviceEnvironments(out)
	}
	p.References = append(p.References, keepReferences(p.Services, environ, probe)...)
	return p, bake, nil
}

// bakeInput is the Compose file bake builds from: each service with build:,
// with only its build and image. Bake evaluates every variable of the file
// it reads, so a deploy-time ${DB_PASSWORD:?} in a service's environment
// would stop the build; build settings (args, x-bake) stay as written.
func bakeInput(config []byte) ([]byte, error) {
	var doc struct {
		Services map[string]map[string]json.RawMessage `json:"services"`
		Secrets  json.RawMessage                       `json:"secrets,omitempty"`
	}
	if err := json.Unmarshal(config, &doc); err != nil {
		return nil, err
	}
	services := map[string]map[string]json.RawMessage{}
	for name, svc := range doc.Services {
		if svc["build"] == nil {
			continue
		}
		keep := map[string]json.RawMessage{"build": svc["build"]}
		if svc["image"] != nil {
			keep["image"] = svc["image"]
		}
		services[name] = keep
	}
	out := map[string]any{"services": services}
	if len(doc.Secrets) > 0 { // build secrets name them
		out["secrets"] = doc.Secrets
	}
	return json.Marshal(out)
}

// writeBakeFile writes bake's input to a temporary file. JSON is YAML, and the
// .yaml name makes bake read it as a Compose file.
func writeBakeFile(data []byte) (string, error) {
	f, err := os.CreateTemp("", "meteorcli-bake-*.yaml")
	if err != nil {
		return "", err
	}
	_, err = f.Write(data)
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		_ = os.Remove(f.Name())
		return "", err
	}
	return f.Name(), nil
}

func findComposeFile(given string) (string, error) {
	if given != "" {
		if _, err := os.Stat(given); err != nil {
			return "", err
		}
		return given, nil
	}
	for _, name := range composeFiles {
		if _, err := os.Stat(name); err == nil {
			return name, nil
		}
	}
	return "", nil
}

// buildAndPush builds the services with build:, pushes each image to the
// registry and points the service at the pushed image, pinned to its digest.
func buildAndPush(ctx context.Context, env *Env, d registry.Docker, config []byte, builds []stackfile.Build, services []map[string]any, o pushOptions) error {
	tag := o.tag
	if tag == "" {
		tag = now().UTC().Format("20060102-1504")
	}
	targets := map[string]string{}
	pushedBy := map[string]string{}
	var names []string
	for _, b := range builds {
		target, err := pushTarget(d.Account, b, tag)
		if err != nil {
			return fmt.Errorf("service %s: %w", b.Service, err)
		}
		// Two builds pushed to one tag: the second would replace the first. No
		// tag is Docker's :latest.
		key := target
		if _, t := splitTag(target); t == "" {
			key += ":latest"
		}
		if other, taken := pushedBy[key]; taken {
			return fmt.Errorf("services %s and %s would both be pushed as %s; give them distinct image names", other, b.Service, key)
		}
		pushedBy[key] = b.Service
		targets[b.Service] = target
		names = append(names, b.Service)
	}
	for _, b := range builds {
		serviceNamed(services, b.Service)["image"] = targets[b.Service]
	}
	if o.dryRun {
		return nil
	}
	platforms, err := platformList(o.platform)
	if err != nil {
		return err
	}
	builder, err := ensureBuilder(ctx, env, o.builder, d.Account.Host)
	if err != nil {
		return err
	}
	file, err := writeBakeFile(config)
	if err != nil {
		return err
	}
	defer os.Remove(file)
	meta, err := os.CreateTemp("", "meteorcli-bake-*.json")
	if err != nil {
		return err
	}
	_ = meta.Close()
	defer os.Remove(meta.Name())
	// One bake builds every service for every platform and pushes each as one
	// multi-platform image; devices pull the platform they run on. The output
	// replaces any x-bake output (--push would only be added to it).
	args := []string{"bake", "-f", file, "--builder", builder, "--metadata-file", meta.Name()}
	for _, name := range names {
		args = append(args, "--set", name+".tags="+targets[name], "--set", name+".platform="+strings.Join(platforms, ","),
			"--set", name+".output=type=registry")
	}
	fmt.Fprintf(env.Stdout, "Building %s for %s\n", strings.Join(names, ", "), strings.Join(platforms, ", "))
	if err := d.Buildx(ctx, append(args, names...)...); err != nil {
		return buildFailed(err, platforms)
	}
	digests, err := bakeDigests(meta.Name())
	if err != nil {
		return err
	}
	for _, name := range names {
		fmt.Fprintf(env.Stdout, "Pushed %s\n", targets[name])
		if digest := digests[name]; digest != "" {
			serviceNamed(services, name)["image_digest"] = digest
		}
	}
	return nil
}

// defaultPlatforms are 64-bit Raspberry Pi (and other arm64 boards) and PCs.
const defaultPlatforms = "linux/arm64,linux/amd64"

// builderName is the buildx builder meteorcli makes when none is given: the
// docker driver of a plain Docker install cannot build several platforms.
const builderName = "meteorcli"

var platformRe = regexp.MustCompile(`^[a-z0-9]+/[a-z0-9_]+(/v[0-9]+)?$`)

// platformList splits "linux/arm64,linux/amd64"; empty means defaultPlatforms.
func platformList(text string) ([]string, error) {
	if strings.TrimSpace(text) == "" {
		text = defaultPlatforms
	}
	var out []string
	seen := map[string]bool{}
	for _, p := range strings.Split(text, ",") {
		p = strings.TrimSpace(p)
		if !platformRe.MatchString(p) {
			return nil, fmt.Errorf("--platform %q: use os/arch such as linux/arm64 or linux/arm/v7", p)
		}
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	return out, nil
}

// ensureBuilder returns the builder to use: the one given, else meteorcli's
// own docker-container builder, made the first time. BuildKit runs in a
// container there and knows nothing of Docker's insecure-registries, so a
// registry reached over plain HTTP (localhost, a private address) gets a
// builder of its own that uses HTTP for that host and the host's network,
// where localhost is this machine.
func ensureBuilder(ctx context.Context, env *Env, given, host string) (string, error) {
	if given != "" {
		return given, nil
	}
	name := builderName
	plainHTTP := host != "" && registry.PlainHTTP(host)
	if plainHTTP {
		name += "-" + strings.NewReplacer(".", "-", ":", "-", "[", "", "]", "").Replace(host)
	}
	if _, err := dockerOutput(ctx, env, nil, "buildx", "inspect", name); err == nil {
		return name, nil
	}
	create := []string{"buildx", "create", "--name", name, "--driver", "docker-container"}
	if plainHTTP {
		config, err := buildkitdConfig(host)
		if err != nil {
			return "", err
		}
		create = append(create, "--driver-opt", "network=host", "--buildkitd-config", config)
	}
	fmt.Fprintf(env.Stdout, "Making the buildx builder %s (multi-platform builds)\n", name)
	if err := docker(ctx, env, create...); err != nil {
		return "", fmt.Errorf("could not make the buildx builder %s: %w", name, err)
	}
	return name, nil
}

// buildkitdConfig writes the BuildKit settings for a plain-HTTP registry next
// to meteorcli's sign-ins and returns the file's path.
var buildkitdConfig = func(host string) (string, error) {
	dir, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	dir = filepath.Join(dir, "meteorcli")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	path := filepath.Join(dir, "buildkitd-"+strings.NewReplacer(":", "-", "[", "", "]", "").Replace(host)+".toml")
	body := fmt.Sprintf("[registry.%q]\n  http = true\n  insecure = true\n", host)
	return path, os.WriteFile(path, []byte(body), 0o600)
}

// buildFailed adds how to build for other CPUs when that is the likely cause.
func buildFailed(err error, platforms []string) error {
	var foreign []string
	for _, p := range platforms {
		if arch := strings.Split(p, "/")[1]; arch != goruntime.GOARCH {
			foreign = append(foreign, arch)
		}
	}
	if len(foreign) == 0 {
		return err
	}
	return fmt.Errorf("%w\nBuilding for %s on this %s machine needs QEMU emulation. On Linux, install it once with:\n  docker run --privileged --rm tonistiigi/binfmt --install %s\n(Docker Desktop has it.) Or build for this machine only: --platform linux/%s",
		err, strings.Join(foreign, ", "), goruntime.GOARCH, strings.Join(foreign, ","), goruntime.GOARCH)
}

// bakeDigests reads the image digest of each target from a bake metadata file.
func bakeDigests(path string) (map[string]string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var meta map[string]json.RawMessage
	if len(bytes.TrimSpace(data)) == 0 {
		return map[string]string{}, nil
	}
	if err := json.Unmarshal(data, &meta); err != nil {
		return nil, fmt.Errorf("reading the build's metadata: %w", err)
	}
	out := map[string]string{}
	for target, raw := range meta {
		var t struct {
			Digest string `json:"containerimage.digest"`
		}
		if json.Unmarshal(raw, &t) == nil && strings.HasPrefix(t.Digest, "sha256:") {
			out[target] = t.Digest
		}
	}
	return out, nil
}

// pushTarget is where a built image goes: its own name when it is in the
// account's namespace already, else its last path part in that namespace,
// with its tag or the push's tag.
func pushTarget(a registry.Account, b stackfile.Build, tag string) (string, error) {
	prefix := a.Host + "/" + a.Namespace + "/"
	if strings.HasPrefix(b.Image, prefix) {
		// The whole path is kept; --tag (or the time) when it names no tag.
		if _, imageTag := splitTag(b.Image); imageTag == "" {
			return a.Image(b.Image + ":" + tag)
		}
		return a.Image(b.Image)
	}
	repo, imageTag := splitTag(b.Image)
	if !b.Explicit || imageTag == "" {
		imageTag = tag
	}
	return a.Image(repo[strings.LastIndex(repo, "/")+1:] + ":" + imageTag)
}

// splitTag splits "host:5000/a/b:1.0" into "host:5000/a/b" and "1.0".
func splitTag(image string) (repo, tag string) {
	image, _, _ = strings.Cut(image, "@")
	i := strings.LastIndex(image, ":")
	if i < 0 || strings.Contains(image[i:], "/") {
		return image, ""
	}
	return image[:i], image[i+1:]
}

// checkSets refuses a --set that is not SERVICE=IMAGE or SERVICE=:TAG, or
// names no service of the stack.
func checkSets(services []map[string]any, sets []string) error {
	for _, set := range sets {
		name, image, ok := strings.Cut(set, "=")
		if !ok || name == "" || image == "" {
			return fmt.Errorf("--set %q: use SERVICE=IMAGE or SERVICE=:TAG", set)
		}
		if serviceNamed(services, name) == nil {
			return fmt.Errorf("--set %q: the stack has no service %s", set, name)
		}
	}
	return nil
}

func applySets(services []map[string]any, sets []string) error {
	if err := checkSets(services, sets); err != nil {
		return err
	}
	for _, set := range sets {
		name, image, _ := strings.Cut(set, "=")
		svc := serviceNamed(services, name)
		if strings.HasPrefix(image, ":") {
			current, _ := svc["image"].(string)
			repo, _ := splitTag(current)
			image = repo + image
		}
		svc["image"] = image
		delete(svc, "image_digest") // the server pins the new image
	}
	return nil
}

func serviceNamed(services []map[string]any, name string) map[string]any {
	for _, s := range services {
		if s["name"] == name {
			return s
		}
	}
	return nil
}

// servicesOf returns a saved stack's services with the digests the server
// pinned, so services no --set changes keep their image even if its tag moved.
func servicesOf(spec map[string]any) []map[string]any {
	list, _ := spec["services"].([]any)
	out := make([]map[string]any, 0, len(list))
	for _, item := range list {
		if m, ok := item.(map[string]any); ok {
			copied := make(map[string]any, len(m))
			for k, v := range m {
				copied[k] = v
			}
			out = append(out, copied)
		}
	}
	return out
}

func stringMap(v any) map[string]string {
	m, _ := v.(map[string]any)
	if len(m) == 0 {
		return nil
	}
	out := make(map[string]string, len(m))
	for k, val := range m {
		out[k] = fmt.Sprint(val)
	}
	return out
}

func stringList(v any) []string {
	list, _ := v.([]any)
	var out []string
	for _, item := range list {
		if s, ok := item.(string); ok {
			out = append(out, s)
		}
	}
	return out
}

func signedInStacks(ctx context.Context, env *Env, host string) (stackClient, error) {
	d, err := signedInDocker(env, host)
	if err != nil {
		return nil, err
	}
	return stackAPI(ctx, d.Account)
}

func runStackList(ctx context.Context, env *Env, args []string) int {
	fl := newFlags(env, "stack ls", "[--registry HOST]")
	host := fl.String("registry", "", "Registry to use (default: the newest sign-in).")
	if code, done := parseFlags(fl, args); done {
		return code
	}
	api, err := signedInStacks(ctx, env, *host)
	if err != nil {
		return failRegistry(env, err)
	}
	stacks, err := api.List(ctx)
	if err != nil {
		return failRegistry(env, err)
	}
	if len(stacks) == 0 {
		fmt.Fprintln(env.Stdout, "No stacks yet. Save one with 'meteorcli stack push'.")
		return 0
	}
	w := tabwriter.NewWriter(env.Stdout, 0, 4, 2, ' ', 0)
	fmt.Fprintln(w, "NAME\tVERSION\tSERVICES\tSAVED")
	for _, s := range stacks {
		var names []string
		for _, svc := range servicesOf(s.Spec) {
			names = append(names, fmt.Sprint(svc["name"]))
		}
		fmt.Fprintf(w, "%s\t%s\t%s\t%s\n", s.Name, s.Version, strings.Join(names, ","), s.CreatedAt)
	}
	_ = w.Flush()
	return 0
}

func runStackGet(ctx context.Context, env *Env, args []string) int {
	fl := newFlags(env, "stack get", "[--registry HOST] NAME")
	host := fl.String("registry", "", "Registry to use (default: the newest sign-in).")
	names, code, done := parseInterspersed(fl, args)
	if done {
		return code
	}
	if len(names) != 1 {
		fl.Usage()
		return 2
	}
	api, err := signedInStacks(ctx, env, *host)
	if err != nil {
		return failRegistry(env, err)
	}
	s, err := api.Get(ctx, names[0])
	if errors.Is(err, registry.ErrNoStack) {
		err = fmt.Errorf("there is no stack named %s", names[0])
	}
	if err != nil {
		return failRegistry(env, err)
	}
	out, _ := json.MarshalIndent(map[string]any{
		"name": s.Name, "version": s.Version, "device_type_ids": s.DeviceTypeIDs, "spec": s.Spec,
	}, "", "  ")
	fmt.Fprintln(env.Stdout, string(out))
	return 0
}

// configKeep is the environment `docker compose config` gets: where docker
// finds its CLI plugins and the project's name and profiles. Reading a file
// needs no engine, so nothing else (no DOCKER_PASSWORD, no tokens) is passed.
var configKeep = []string{"PATH", "HOME", "DOCKER_CONFIG", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES"}

// configEnviron is configKeep from the shell, else from .env (as Compose reads it).
func configEnviron(environ []string, dotenv map[string]string) []string {
	shell := map[string]string{}
	for _, kv := range environ {
		name, value, _ := strings.Cut(kv, "=")
		shell[name] = value
	}
	var out []string
	for _, name := range configKeep {
		if v, ok := shell[name]; ok {
			out = append(out, name+"="+v)
		} else if v, ok := dotenv[name]; ok && strings.HasPrefix(name, "COMPOSE_") {
			out = append(out, name+"="+v)
		}
	}
	return out
}

// keepReferences turns back into ${NAME} a service variable that Compose
// filled in from what it was given for NAME: a bare "- HOME" (some Compose
// versions resolve it), whose developer's value must not be shipped. An
// explicit "HOME: /root" stays as written, even when it is the same value.
//
// Compose's output cannot tell the two apart, so probe reads the file again
// with each given value changed harmlessly (environ in, service name to its
// variables out): an entry that follows the change came from the variable.
// When probing fails, every candidate is a reference: never ship a local
// value. It returns the names it turned back.
func keepReferences(services []map[string]any, environ []string, probe func([]string) (map[string]map[string]string, error)) []string {
	given := map[string]string{}
	for _, kv := range environ {
		name, value, _ := strings.Cut(kv, "=")
		given[name] = value
	}
	type candidate struct{ service, name string }
	var candidates []candidate
	for _, svc := range services {
		service, _ := svc["name"].(string)
		vars, _ := svc["environment"].(map[string]string)
		for name, value := range vars {
			if v, ok := given[name]; ok && v == value {
				candidates = append(candidates, candidate{service, name})
			}
		}
	}
	if len(candidates) == 0 {
		return nil
	}
	probed, err := probe(probeEnviron(environ))
	if err != nil {
		probed = nil
	}
	var names []string
	for _, svc := range services {
		service, _ := svc["name"].(string)
		vars, _ := svc["environment"].(map[string]string)
		for _, c := range candidates {
			if c.service != service {
				continue
			}
			if got, ok := probed[service][c.name]; ok && got == vars[c.name] {
				continue // the same with another given value: written out in the file
			}
			vars[c.name] = "${" + c.name + "}"
			names = append(names, c.name)
		}
	}
	sort.Strings(names)
	return names
}

// probeEnviron changes each value without changing what it means to Compose:
// the same directory (a trailing "/"), one more PATH entry, a profile twice.
func probeEnviron(environ []string) []string {
	out := make([]string, 0, len(environ))
	for _, kv := range environ {
		name, value, _ := strings.Cut(kv, "=")
		switch name {
		case "HOME", "DOCKER_CONFIG":
			if strings.HasSuffix(value, "/") {
				value += "."
			} else {
				value += "/"
			}
		case "PATH":
			value += string(os.PathListSeparator) + "/nonexistent/meteorcli-probe"
		case "COMPOSE_PROJECT_NAME":
			value += "-probe"
		case "COMPOSE_PROFILES":
			if value != "" {
				value += "," + strings.Split(value, ",")[0]
			}
		}
		out = append(out, name+"="+value)
	}
	return out
}

// serviceEnvironments reads each service's variables from `compose config`
// JSON (a map, or a list of NAME=value). A bare name has no value.
func serviceEnvironments(data []byte) (map[string]map[string]string, error) {
	var doc struct {
		Services map[string]struct {
			Environment json.RawMessage `json:"environment"`
		} `json:"services"`
	}
	if err := json.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	out := map[string]map[string]string{}
	for name, svc := range doc.Services {
		vars := map[string]string{}
		var asMap map[string]*string
		var asList []string
		switch {
		case len(svc.Environment) == 0:
		case json.Unmarshal(svc.Environment, &asMap) == nil:
			for k, v := range asMap {
				if v != nil {
					vars[k] = *v
				}
			}
		case json.Unmarshal(svc.Environment, &asList) == nil:
			for _, kv := range asList {
				if k, v, ok := strings.Cut(kv, "="); ok {
					vars[k] = v
				}
			}
		}
		out[name] = vars
	}
	return out, nil
}

// readDotenv reads a Compose .env file: NAME=value lines, with optional
// "export ", quotes and # comments. A missing file is empty.
func readDotenv(path string) (map[string]string, error) {
	data, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return map[string]string{}, nil
	}
	if err != nil {
		return nil, err
	}
	out := map[string]string{}
	for _, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSpace(strings.TrimSuffix(line, "\r"))
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		// Compose takes NAME=value and NAME: value.
		entry := strings.TrimPrefix(line, "export ")
		at := strings.IndexAny(entry, "=:")
		if at < 0 {
			continue
		}
		name, value := entry[:at], entry[at+1:]
		name, value = strings.TrimSpace(name), strings.TrimSpace(value)
		switch {
		case len(value) >= 2 && value[0] == '\'' && strings.Contains(value[1:], "'"):
			value = value[1 : 1+strings.Index(value[1:], "'")]
		case len(value) >= 2 && value[0] == '"' && strings.Contains(value[1:], `"`):
			value = strings.ReplaceAll(value[1:1+strings.Index(value[1:], `"`)], `\n`, "\n")
		default:
			if i := strings.Index(value, " #"); i >= 0 {
				value = strings.TrimSpace(value[:i])
			}
		}
		out[name] = value
	}
	return out, nil
}
