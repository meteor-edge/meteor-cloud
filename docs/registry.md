# Container registry

An organization can push its container images to MeteorCloud with plain `docker push`. The
registry is [CNCF Distribution](https://distribution.github.io/distribution/) v3 (`registry:3.1.2`,
Apache 2.0). It stores images; the control plane decides who may push and pull.

It is **on by default** wherever the platform has HTTPS and a name for it (below). You can push, pull and browse images, and deploy them to devices. More is
planned ([#143](https://github.com/meteor-edge/meteor-cloud/issues/143)).

## Push an image

1. Console → **Settings → Registry** → create a token. It is shown once.
2. Sign in. The password is the token; the user name can be anything:

```bash
docker login registry.example.com -u me
docker tag my-app registry.example.com/acme/my-app:1.0
docker push registry.example.com/acme/my-app:1.0
```

`acme` is the organization's **namespace**, shown on the same page. It starts as the organization's
slug and never changes, so renaming the organization does not move its images. A deleted
organization's namespace is never given to another one (a new organization with that slug gets
`acme-2`).

## Push and run in 2 minutes

`meteorcli` on a Linux laptop or CI machine (the binary alone; no agent or enrollment needed), with Docker:

```bash
meteorcli login registry.example.com     # paste a token from Settings → Registry
docker build -t my-app:1.0 .
meteorcli push my-app:1.0                # → registry.example.com/<org>/my-app:1.0
```

Then **Images → my-app → Run**, choose a device, turn on **Public URL**, and **Run**.

- `push LOCAL NAME:TAG` pushes under another name; `meteorcli pull my-app:1.0` pulls; `logout` forgets
  the sign-in (revoke the token in the console to end it). `--registry` picks one of several sign-ins.
- CI: set `METEORCLI_REGISTRY_TOKEN` to a robot token instead of pasting.
- The token is kept in `~/.config/meteorcli/registry.json` (0600) and not shown while you paste it. Push and pull use a private copy of
  your Docker settings, so `~/.docker/config.json` is not changed.
- For plain `docker push` and `docker compose`, use the credential helper: link
  `docker-credential-meteorcli` to `meteorcli` on your `PATH` and add
  `"credHelpers": {"registry.example.com": "meteorcli"}` to `~/.docker/config.json`.
- Build for the device's CPU: `docker buildx build --platform linux/arm64 …`.

## Push a stack

`meteorcli stack push` turns the Compose file you run locally into a [stack](fleet/artifacts.md#stacks)
version. It needs a token whose access is **Push and save stacks** (`stack`): a push token that may also
create artifacts (the creator needs `image.push` and `artifact.create`; a personal one follows its
owner's role).

```bash
meteorcli login registry.example.com     # a "Push and save stacks" token
cd my-project && meteorcli stack push    # reads compose.yaml
```

1. Reads the file with `docker compose config --format json --no-interpolate`, run without your
   variables (no `.env`; only `PATH`, `HOME`, `DOCKER_CONFIG`, `COMPOSE_PROJECT_NAME` and
   `COMPOSE_PROFILES`), so `${VAR}`s and bare `- NAME` entries stay references and no value from
   your shell or `.env` ends up in the stack (a bare `- HOME` stays `${HOME}`). Image names are the
   exception: `image: web:${TAG:-1.0}` uses `$TAG` from your shell (even when set empty), then
   `.env`, as `docker compose build` does.
2. Builds the services with `build:` for the devices' platforms and pushes each as one
   multi-platform image to the organization's namespace: its own tag, or `--tag` (default: the time,
   such as `20261201-2215`). See [Building for Raspberry Pi](#building-for-raspberry-pi).
3. Saves the next version (`--version` for another). The server pins every image to its digest and
   renders the `compose.yaml` devices get. A stack that exists keeps its Compose project, env,
   secrets and device types; the stack name is the Compose project name unless `--name` is given.

- What a stack cannot hold is printed as a warning and left out: `env_file:` (write the values under
  `environment`, passwords as secrets), `container_name`, anonymous volumes, top-level `secrets:`, …
- Binds of files or folders inside the project (`./nginx.conf:/etc/nginx/nginx.conf:ro`,
  `./html:/usr/share/nginx/html`) are shipped with the stack as its [files](fleet/artifacts.md#stacks):
  only what services mount is sent, minus what `.dockerignore` and `.meteorignore` list (same
  patterns: `*`, `**`, `!` to keep). Links are refused, and so is mounting the whole project folder.
  `--set` alone keeps the saved version's files.
- `--secret NAME` (repeatable) makes `${NAME}` a [stack secret](fleet/artifacts.md#stacks), whose value
  each deploy gives. A `${NAME}` that is neither a secret nor stack env is reported.
- CI bump without the file: `meteorcli stack push --name shop --set web=:1.5` saves the next version
  of `shop` with a new tag of `web`'s image (`--set web=IMAGE` for any image). The other services
  keep the digests they were saved with. A `--set` is checked before anything is built or pushed,
  and is refused for a service this run builds (use `--tag`, or `--no-build`).
- Two built services that would be pushed to the same tag are refused before anything is built.
- `--no-build` uses images pushed already; `--dry-run` prints the stack and touches nothing;
  `--device-type ID` (repeatable) picks device types.
- `meteorcli stack build` builds the `build:` services the same way without pushing or saving
  anything, to check they build (see below).
- `meteorcli stack ls` lists stacks (newest version each); `meteorcli stack get NAME` prints one.
- API (HTTP Basic, password = the token): `GET /api/v1/registry/stacks`, `GET …/stacks/{name}`,
  `POST …/stacks` with the stack builder's body. Other tokens get `403 stack_push_not_allowed`; a
  token limited to a repository prefix may only use images under it (`403 image_not_allowed`).
- `meteorcli` builds for Linux (amd64, arm64, 32-bit ARM); on macOS or Windows run it in WSL, a Linux VM
  or the CI runner.


### Building for Raspberry Pi

A laptop is usually `linux/amd64` and a Raspberry Pi 4 or 5 on a 64-bit OS is `linux/arm64`, so an
image built the plain way does not start on the Pi (`exec format error`). `stack build` and
`stack push` build with [`docker buildx bake`](https://docs.docker.com/build/bake/) for several
platforms at once: by default **`linux/arm64,linux/amd64`** (64-bit Pi and other arm64 boards, and
PCs). meteorcli knows nothing about your fleet, so give others with `--platform`, for example
`--platform linux/arm/v7` for a 32-bit Pi OS.

```bash
meteorcli stack build                          # check it builds for Pi and PC; nothing is pushed
meteorcli stack build --platform linux/arm64   # one platform: loaded into local Docker to try
meteorcli stack push                           # builds both, pushes one multi-platform image per service
```

- Devices pull the platform they run on from the multi-platform image; the stack pins its digest.
- Several platforms need a buildx builder with the `docker-container` driver: meteorcli makes one
  named `meteorcli` the first time (`--builder NAME` uses another).
- Building for another CPU than the machine's runs under QEMU emulation, which is slower. Docker
  Desktop has it; on Linux install it once with
  `docker run --privileged --rm tonistiigi/binfmt --install arm64,arm` (`arm64` for
  `linux/arm64`, `arm` for `linux/arm/v7` and `v6`; meteorcli names the ones missing when a build
  fails for that reason).
- With several platforms, `stack build` keeps the result only in the build cache: Docker can hold
  one platform of an image locally.
## Images page

Console → **Software → Artifacts → Docker images → Registry images** lists the organization's images with tags, digest, platforms, size,
who pushed them, and the pull command. Owners and admins can delete a tag or a whole image. The same
is in the API under `/api/v1/organizations/{id}/registry/images`.

The list is a copy of what the registry holds. The registry tells the API about every push and
delete, and the API compares both at start and every hour (`REGISTRY_RECONCILE_INTERVAL_SECONDS`, 0
turns it off), or now with `python -m app.cli registry-reconcile`. Deleting removes the tag; the data
stays in storage, and the image can still be pulled by digest.

**Every push is an artifact version.** A push of `acme/team/web:1.4` makes the
[artifact](fleet/artifacts.md#versions) `team/web` version `1.4` (kind `docker`, source
`registry_image`, pinned by digest), so it shows under **Artifacts** with the uploaded ones. The
digest is the identity and the tag the version: pushing `1.4` again with other content makes a new
version and marks the old one **tag moved**; the old one stays deployable and a rollback target.
Tags that cannot be a version (longer than 64 characters or starting with `_`) get no artifact.
Images pushed before this existed get their artifacts from the next comparison. Deleting an artifact
version does not delete the tag, and the version does not come back until the tag is pushed again.

## Run an app

**Images → Run**, or **device → Software → Run an app**: choose an image and tag (or a public image),
ports (default `8080 → 8080`), environment, and **Public URL**. The sheet follows it from "Waiting for
the device" over "Pulling and starting" to "Healthy" or "Failed", then offers **Open URL**.

It deploys the image's artifact version (a pushed image already is one; a public image gets an
`external_image` artifact named after the repository, version from the tag, made once) with an
immediate Deploy to that one device, plus the public address. The app's settings are the Deploy's
overrides. Needs `deployment.create`, and `endpoint.create` for the URL; operators can run apps
without being able to manage artifacts. A device has one app per name
(`app_exists`).

The settings form is shared with the **Settings** step of a [Deploy](fleet/deployments.md)
of a single-container artifact, so the same options are there.

| Setting | Meaning |
| --- | --- |
| Secret environment values | Stored encrypted, fetched by the device when it starts the app, never returned by the API. On the device they are visible to root (`docker inspect`). One line per value. Other values can be read by everyone who can read deployments |
| Volumes | `name:/path` or `name:/path:ro`. Docker volumes named `<app>-<name>`, kept when the app is updated or removed. Paths on the device cannot be mounted here, and nothing under `/dev` (a volume there is an empty directory, not the device) |
| Devices | `/dev/video0`, or `/dev/ttyUSB0:/dev/ttyACM0:rw` (path in the container, permissions). Each is a `--device` |
| Host paths | `/path/on/device:/path/in/container`, or with `:ro`. Never the whole file system, and nothing at `/run` or under `/run/secrets` (`/run/udev` is fine) |
| Privileged | `--privileged`: full access to the device |
| Memory, CPU | Limits of the container |

Devices, host paths and privileged mode follow the same rules as a [stack's](fleet/artifacts.md#stacks):
the device's type must allow each of them in its **Host access** settings
([`capabilities.stack`](fleet/device-types.md#host-access)). A device without a type allows none of it.
Otherwise the run is refused (`422 host_access_not_allowed`) and the message names what is missing; the
sheet says it before **Run**. This applies to every Deploy of a `docker` artifact with these settings.

An agent too old for the registry or for these settings is refused (`agent_update_needed`; devices,
host paths and privileged mode need the agent feature `host_access`).

A Raspberry Pi camera app, on a device type that allows `/dev/video*`, the host path `/run/udev` and
privileged containers:

```bash
curl -X POST "$API/api/v1/organizations/$ORG/devices/$DEVICE/apps/run" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"image": "meter-reader:arm64", "registry": null, "ports": ["8090:8080"],
       "env": {"CAMERA_SOURCE": "/dev/video0", "CAMERA_BACKEND": "picamera2"},
       "volumes": ["data:/var/lib/app"], "devices": ["/dev/video0", "/dev/video1"],
       "binds": ["/run/udev:/run/udev:ro"], "privileged": true}'
```

**device → Software → Apps** lists running apps. **Edit** changes settings and deploys again;
**Update** appears when the tag points to a newer image or a newer tag was pushed. Each makes a new
Deploy. A failed update rolls back to the Deploy before; an app with secrets needs the server for
that.

```bash
curl -X POST "$API/api/v1/organizations/$ORG/devices/$DEVICE/apps/run" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"image": "my-app:1.0", "ports": ["8080:8080"], "endpoint": {}}'
# change: POST …/apps/my-app/redeploy {"image": "my-app:2.0"}     list: GET …/apps/deployed
```

## Deploy to devices

Every pushed tag is a `docker` artifact version pinned to its digest
([Artifacts](fleet/artifacts.md#kind-source-and-spec)): deploy it like any artifact, with settings
as overrides:

```json
{"artifact_id": "<uuid>", "target": {"device_ids": ["<uuid>"]}, "overrides": {"ports": ["8080:8080"]}}
```

The device's desired software carries `"registry": "meteorcloud"` and the digest. Moving the tag
later makes a new version and does not change this one. A Deploy skips devices whose CPU (with its ARM version, such as
`arm/v7`) the image was not built for,
and fails with `image_platform_mismatch` when that is all of them.

Devices need no registry token. For desired software the agent asks for a password that works for
30 minutes, only for that repository, only to pull, and only while that Deploy stays desired on that
device (or is one the device ran, for a rollback). It exists on the device only while the image is pulled, in a private temporary Docker config.
An image that is already on the device is not pulled again. The device must reach the registry host, and
needs an agent from this version on; an older agent fails with Docker's "denied" or "unauthorized".

Stacks can use registry images too: see
[Installing on devices](fleet/artifacts.md#installing-on-devices).

## Tokens

| | Personal | Robot |
| --- | --- | --- |
| For | A person's laptop | CI |
| Acts as | That member, with their **current** role | The organization |
| Who creates it | Members with `image.read` (`image.push` for push) | Owners and admins |
| Stops working | Revoked, expired, member removed (unless they are a [platform admin](authorization/rbac.md#platform-admins-whole-installation)) or account disabled | Revoked or expired |
| Limit to a path | No | Optional: `ci` allows `ci` and `ci/*` |

A client that already has an access token keeps its access until that expires (5 minutes by
default, `REGISTRY_TOKEN_TTL_SECONDS`), also after a revoke or role change.

"Push" includes pull. Owners and admins see and can revoke every token of the organization; others
see their own. Only a SHA-256 hash is stored. "Log out everywhere" does not revoke registry tokens.

In CI:

```bash
echo "$REGISTRY_TOKEN" | docker login registry.example.com -u robot --password-stdin
```

Permissions: `image.read` (every role), `image.push` (owner, admin, developer), `image.delete`
(owner, admin). See [RBAC](authorization/rbac.md).

## Turn it on or off

It needs a host name, normally `registry.<domain>` ([DNS](dns.md); the `*` record covers it), and HTTPS.

**AWS (`make aws-up`)**: on with `cloud_app` when the platform has HTTPS and the registry a host name:
`platform.domain` gives both (unless `network.allow_https` is false). With only an `https://`
`platform.public_url`, set `services.registry.public_host` too.
`services.registry.enabled: false` in `installation.yaml` turns it off.

**Ansible / `make up`**: on when `platform_domain` is set and `platform_public_url` is `https://` (what
`make up PLATFORM_DOMAIN=…` does). `registry_enabled: false` turns it off. When your own proxy ends TLS
and `platform_domain` is empty, set `registry_enabled: true`, `registry_public_host` and an `https://`
`platform_public_url`. Run the install again after a change.

**Helm**: on once `registry.host` is set (with `ingress.enabled` and `config.publicUrl`). Serve both over
HTTPS (`registry.ingress.tls`, or TLS at the ingress controller): logins go over them.
`registry.enabled: false` turns it off.

**Compose** (`make dev`): `.env.example` has `registry` in `COMPOSE_PROFILES` and the laptop values below
(`localhost:5001`). To turn it off, run `make stop`, remove both and start again. The variables:

| Variable | Example | Meaning |
| --- | --- | --- |
| `REGISTRY_PROVIDER` | `distribution` | `none` (default) turns the registry off |
| `REGISTRY_PUBLIC_HOST` | `registry.example.com` | Host people push to; also the token audience |
| `REGISTRY_TOKEN_REALM` | `https://example.com/api/v1/registry/token` | Public address of the token endpoint |
| `REGISTRY_STORAGE_BUCKET` | | S3 only. Empty: the artifact bucket |
| `REGISTRY_STORAGE_PREFIX` | `registry` | S3 only. Prefix in the bucket |
| `REGISTRY_INTERNAL_URL` | `http://registry:5000` | How the API reaches the registry (default fits Compose; Helm sets it) |
| `REGISTRY_EVENTS_URL` | `http://backend:8000/internal/registry/events` | Where the registry sends push notifications (default fits Compose; Helm sets it) |
| `REGISTRY_ORG_QUOTA_BYTES` | `0` | Image bytes one organization may store; 0 is unlimited (Helm `registry.orgQuotaBytes`, Ansible `registry_org_quota_bytes`) |
| `REGISTRY_TOKEN_TTL_SECONDS` | `300` | Lifetime of access tokens |
| `REGISTRY_TOKEN_RATE_LIMIT_REQUESTS` | `600` | Token requests per source IP per minute |

On a laptop use `REGISTRY_PUBLIC_HOST=localhost:5001`, `REGISTRY_PORT=5001` and
`REGISTRY_TOKEN_REALM=http://localhost:8000/api/v1/registry/token`; Docker accepts plain HTTP on
`localhost` only. A registry on a private address (such as `192.168.1.20:5000`) needs that address
in Docker's `insecure-registries`. `meteorcli stack push` builds in BuildKit, which does not read
that setting: for a localhost or private-address registry it makes a builder of its own,
`meteorcli-<host>` (such as `meteorcli-192-168-1-20-5000`), on the host's network and with plain HTTP
for that host only (`~/.config/meteorcli/buildkitd-<host>.toml`). With `--builder NAME` configure
that builder yourself. `meteorcli login` uses plain HTTP for localhost and for a private
address, and `meteorcli login localhost:5001` follows a private sign-in URL and saves the host the
server reports. The token is not sent to any other HTTP address. Traefik gets a certificate for the
registry host when `PLATFORM_DOMAIN` is set.

**Helm**:

```yaml
config: { publicUrl: https://fleet.example.com }
ingress: { enabled: true, className: nginx }
registry:
  enabled: true
  host: registry.example.com
  ingress:
    tls: [{ secretName: meteorcloud-registry-tls, hosts: [registry.example.com] }]
```

The chart lifts ingress-nginx's body limit for the registry host. With another controller, set its
own annotations for large uploads in `registry.ingress.annotations`.

## Storage

Images use the same storage choice as [artifacts](fleet/artifacts.md):

- `filesystem`: a volume of its own (`registry_data`, `<platform_root>/data/registry`, or the
  `<release>-registry` claim). One replica only.
- `s3`: any S3-compatible bucket. With AWS S3, or when `OBJECT_STORAGE_PUBLIC_ENDPOINT_URL` equals
  `OBJECT_STORAGE_ENDPOINT_URL`, layers are downloaded straight from the bucket; otherwise they
  pass through the registry. MinIO is for local tests only ([licensing](licensing.md)). Create a
  separate `REGISTRY_STORAGE_BUCKET` yourself; the registry does not create buckets.

**Restoring PostgreSQL to an older backup:** restore image storage from the same time, or empty it.
A namespace claimed after that backup is forgotten by the database, and a new organization could
claim it while the old images are still stored.

**Quota:** once an organization's tagged images reach `REGISTRY_ORG_QUOTA_BYTES`, pushes are refused
until images are deleted; pulls go on. It is checked when a push starts, so the last push can go over.
Layers shared by two images count for each, and untagged images (including those kept for artifact versions) do
not count. Settings → Registry shows the usage.

**Garbage collection:** deleting an image or a tag frees no storage by itself. On Compose, run
`scripts/registry-gc.sh` from `deploy/compose` (`--dry-run` first); the registry is stopped meanwhile.
Images that an artifact version or a Deploy uses are kept by hidden `meteorcloud-pin-…` tags (a `hub/`
image: while any organization uses it), so rollbacks keep working after a tag moved or was deleted. To free an image, delete its tags **and** its
artifact versions; the next comparison removes the pin. On Kubernetes, run
`kubectl exec deploy/<release>-backend -c backend -- python -m app.cli registry-reconcile`, make sure
nobody pushes, and run `registry garbage-collect --delete-untagged /etc/distribution/config.yml` in the
registry pod, then restart it.

**Deleting an organization:** its images are untagged by the next comparison (at most an hour) and
freed by the next garbage collection. Its namespace is never given to another organization.

**Not covered:** `scripts/backup.sh` does not include filesystem images; back up the volume yourself.

## MeteorHub images (`hub/`)

`hub` is a namespace of the whole installation, not of an organization. It holds the images of
MeteorHub apps.

- **Push:** only [platform admins](authorization/rbac.md#platform-admins-whole-installation), with
  one of their own personal **push** tokens (from any organization):
  `docker push registry.example.com/hub/my-gateway:1.0`. Robot tokens never push there.
- **Pull:** every valid token of every organization. A deploy may name a hub image by its full
  name (`registry.example.com/hub/my-gateway:1.0`); devices then get a pull password for it, like
  for the organization's own images.
- The Images page and quotas count only an organization's own namespace.
- No organization is given the namespace `hub`. On an installation where one already had it before
  this, that organization keeps it and the hub namespace stays off.

## How authorization works

1. The client asks the registry and gets a `401` that names the token endpoint and the scope.
2. It calls `GET /api/v1/registry/token` with the registry token as the Basic password.
3. The control plane checks the token and the role, and returns a 5-minute ES256 JWT with only the
   allowed actions, and only inside the organization's namespace (plus `hub/`, see above). The
   catalog scope is never granted.
4. The registry verifies the JWT with a public key set.

The signing key is created on first use and stored encrypted in PostgreSQL. `python -m app.cli
registry-config <dir>` writes `config.yml` and `jwks.json` for the registry. Compose runs it when the
API starts, Helm in an init container. Changing `APP_SECRET_KEY` or `SECRETS_ENCRYPTION_KEY` makes
the stored key unreadable; rotate it then, or whenever you want a new one:

```bash
docker compose exec backend python -m app.cli registry-config /data/registry-config --rotate-key
docker compose restart registry
# Helm: pods write their own configuration
kubectl exec deploy/<release>-backend -c backend -- python -m app.cli registry-config /tmp/registry --rotate-key
kubectl rollout restart deploy/<release>-registry
```

Between the two commands, pushes and pulls are refused. Registry tokens keep working.

Audit: `registry_token.create`, `registry_token.revoke`, `registry_token.use` (refused sign-in of a
known token) and `image.access` (refused push or delete). See [Audit log](audit-log.md).
