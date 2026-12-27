# Artifacts

An **artifact** is an immutable, versioned unit for devices: an app (one container,
or several that devices run with Docker Compose), a systemd unit, or an OS image.
All but OS images can be deployed; OS images are flashed with Meteor Imager or updated over
the air.

In the console, **Software → Artifacts** lists them with one tab per kind (Containers,
Multi-container, systemd Units, OS updates, OS Images). **New app** makes an app; systemd units
and OS images are uploaded files (**Upload systemd unit**, **Upload OS image** on their tabs).
The API and older pages call a multi-container app a *stack*.

## Create an artifact

Open **Software → Artifacts**. **New app** asks what you have:

- **One container image** from a public registry: type its name, such as `nginx:1.29`. The console
  suggests its version, ports and data folders.
- **A Compose file**: paste it. **A folder with files**: drop the folder with `compose.yaml`, its
  configs, `README.md` and `icon.svg`; no zip is needed. Both open the [app editor](#stacks).
- **Download an example** gives a small app that shows how the parts fit together.

OS updates and OS images are uploaded on their own tabs, which the page links to.

An image you push to your organization's registry becomes an app by itself, every push a version
(**Containers → Registry images** has the address and login, [Container registry](../registry.md)).

While you type, the console asks the registry about each image (`POST …/artifacts/images/check`) and
says when it does not exist, has no build for the CPU of your devices (the chosen device types, else
all devices), or keeps data in a folder without a volume. A private registry cannot be asked.
**Save and try on a device** opens the Deploy wizard with the new version.

To give a container app a second container or files, use **Add a container or file** on its page
(files go on the **Files** tab). It makes a multi-container app with the same settings and page. Uninstall the single container from a
device first: both would open the same ports. Data in its volumes does not move along.

The other kinds have their own tab:

- **systemd unit**: **Upload systemd unit**, with a name and a version.
- **OS image**: **Upload OS image**.

Then [deploy it](deployments.md#deploy-software-to-a-device). To change an artifact, add a new
version: existing versions never change.

## What artifacts are for

Artifacts are the thing you deploy: pick a container (`docker`), multi-container (`docker_compose`)
or systemd (`systemd`) artifact version and [Deploy](deployments.md) it. Its install **spec** is the default; a Deploy can
change settings such as ports or env for that rollout (overrides), never the content.

Two kinds hold an operating system: `os_image` is a disk image (`.img`) that
Meteor Imager writes to a new card; `os_update` is an A/B update (a Mender
`.mender` file, or a Kairos image in the registry) that a Deploy installs on devices
already running an A/B image ([OS updates](os-updates.md)).

Artifacts are organization-scoped. An artifact is for one or several
[device types](device-types.md) (`device_type_ids`), for example one OS image for
Raspberry Pi 3, 4 and 5. An empty list means it applies to any device type. A Deploy
skips devices of other types, and devices without a type. The
types can be changed after upload (**Device types** in the artifact's row).
`device_type_id` is still returned (the only type, or null) for older clients.

Name and version are unique among the artifacts of one kind that share a device
type: uploading "Meteor OS 1.0" twice for Raspberry Pi 5 is refused, also when the
second upload lists more types.

## Kind, source and spec

Every artifact has:

- **`kind`**: how a device applies it. `docker` (a container), `docker_compose`,
  `systemd`, `os_update` (an A/B OS update, [OS updates](os-updates.md)), `os_image`.
  (`firmware`, `configuration` and `other` were removed: nothing
  installed them.) `docker`, `docker_compose` and
  `systemd` are the same strings the device agent and signed desired software use for
  workloads.
- **`source`**: where the content is, exactly one of
  - `file`: bytes in object storage, with `file_name`, `size_bytes` and `checksum_sha256`.
    Every uploaded artifact is a file.
  - `registry_image`: an image in the organization's [registry](../registry.md), pinned by
    manifest digest (`image_ref`, `image_digest`, `platforms`).
  - `external_image`: an image in another registry (`image_ref`), pinned by `image_digest`
    when it can be resolved.

  Image sources are always kind `docker` and have no file: their download routes return
  `409 artifact_has_no_file`. Every push to the organization's registry creates one
  ([Container registry](../registry.md#images-page)): name is the repository, version the tag.
  A tag pushed again with other content is a new version; the old one gets `tag_moved_at` and
  stays deployable. The database enforces these rules.
- **`spec`** (optional): install defaults for `systemd`, `docker` and `docker_compose`,
  checked against the same models a Deploy uses (`app/artifacts/kinds.py`): unit name,
  container name, image, ports, env, volumes, resources, compose project, health check.
  Other kinds have no spec; sending one returns `422 invalid_artifact_spec`. `registry` and
  `image_digest` are not part of an artifact spec: where an image is belongs to its source.

Content and spec do not change after the artifact is created: a fix is a new version. That
keeps "deploy version N" and "roll back to version N-1" exact.

## Versions

Artifacts with the same kind and name (case-insensitive) are the versions of one artifact.
There is no separate table: `GET …/artifacts/packages` groups the rows, and
`GET …/artifacts?kind=…&name=…` lists one artifact's versions.

- The **latest** version is the newest upload. Versions are free text (`1.4.0`, `2026.01.09`,
  `v3`, `1.0.0-rc1`); the console suggests the next one by raising the last number
  (`1.4.0` → `1.4.1`), but nothing enforces semver.
- **Upload new version** copies the name, kind, device types and install defaults of the latest
  version into the upload form, so usually only the file and version change.
- **New version with changed settings** (`POST …/artifacts/{id}/versions`) makes a version with
  the same file or image and a different spec, without uploading again. Spec and device types
  are copied unless sent; `"spec": null` clears it. The new row shares the source version's
  stored object, which is deleted with the last version that uses it. A new version of an OS
  image is never shown in Meteor Imager until you publish it.
- **Running on** counts devices that have a version installed now (`device_count` on each
  version, and on the package for all versions together).

## README, icon and settings

`docker`, `docker_compose` and `systemd` artifacts can explain themselves. Their versions page shows a
summary, an icon, a README, the settings and the uploaded files, and **Edit** changes them at any
time without a new version. A new version, a pushed image too, starts with the texts of the version
before it.

- **Settings** (containers and stacks) are the questions a Deploy asks: a label, help and an answer
  (`text`, `number`, `switch`, `choice`, `password`) for one variable. For a container that is an
  environment variable, for a stack a `${NAME}` that a service uses. The other variables are under
  **More settings** in the Deploy wizard. The wizard checks **required** answers; a password is
  stored encrypted, as a [secret](deployments.md) of the Deploy.
- **Web page port** is the port inside the container (and the service of a stack). **Publish on the
  internet** suggests the device port that leads to it.
- **From an app's folder or zip:** `README.md` and `icon.svg` (under 50 KB, no scripts) next to `compose.yaml`
  are used as README and icon. Devices do not get them unless a service mounts them.
- **From a Compose file:** in the app editor, `x-meteorcloud` holds the settings and the web page.
  Without it the stack keeps those of its newest version; `x-meteorcloud: {}` removes them.
  Required passwords go into the stack's `secret_env`.
  `meteorcli stack push` does not read `x-meteorcloud`: label the settings on the versions page.
- **Defaults** apply to a Deploy that gives no value for the variable, through the API when it sends no
  `env`. They win over the value the artifact's own `env` has.

```yaml
services:
  db:
    image: postgres:17
    environment:
      POSTGRES_PASSWORD: ${DB_PASSWORD}
      TZ: ${TZ}
x-meteorcloud:
  web: { service: db, port: 8080 }
  settings:
    DB_PASSWORD: { label: Password, type: password, required: true }
    TZ:
      label: Time zone
      type: choice
      default: UTC
      options: { UTC: UTC, Europe/Berlin: Berlin }
```

## Stacks

A **stack** (multi-container app) is a `docker_compose` artifact made in the app editor: a list
of services (image, ports, env, volumes, start order, health check, limits) from which the control
plane writes the Compose file. Devices run it with `docker compose up` like any Compose artifact,
so deploys, phased rollout, health rollback and "deploy previous version" work unchanged.

- **Spec:** `spec.services` holds the services (model `StackService` in
  `app/artifacts/kinds.py`). Unknown keys are refused, so `build:` and the like never reach a
  device.
- **Host access:** `devices` (`/dev/video0`), `binds` (`/opt/models:/models:ro`),
  `network_mode: host` and `privileged` are only allowed on device types whose
  [host access](device-types.md#host-access) allows them, checked on save and on
  deploy.
- **Networking:** every service joins the stack's own network and reaches the others by service
  name (`mqtt-bridge:1883`). `expose` lists ports only other services use; `ports` publishes on
  the device. Optional `networks` puts services on named networks of the stack.
- **Entrypoint and command:** `entrypoint` and `command` take a list of words and replace the
  image's own. An empty list turns the image's default off; without the field it stays.
  As in Compose, a service with an `entrypoint` (an empty one too) no longer gets the image's own
  command: set `command` as well if it needs one.
- **Shared memory:** `shm_size_mb` sets the size of `/dev/shm` (Docker's default is 64 MB), for
  video apps such as Frigate.
- **Images** are pinned to digests on save. Images of this platform's registry
  (`<host>/<namespace>/web:1.4`) go into `registry_images` and the file keeps the tag (the agent
  pulls the digest and tags it); other images are written as `name:tag@sha256:…` (looked up
  anonymously, `image_not_pinned` warning when that fails).
- **File:** `compose.yaml`, written by `app/artifacts/stacks.py` with every string quoted, so the
  same services always give the same bytes and SHA-256. `$$` writes a literal `$`; `${VAR}` takes
  its value from the stack's `env`.
- **Versions:** saving under an existing name makes the next version (`1`, `2`, …, unless a
  version is given). A stack's spec cannot be changed with `POST …/versions` or uploaded with a
  file (`422 use_stack_builder`): the file must be rendered again.
- **No uploads:** Compose files cannot be uploaded any more (`POST …/artifacts` with kind
  `docker_compose` returns `422 use_stack_builder`); paste a file into the builder's YAML tab
  instead. Compose artifacts uploaded before keep deploying, and **Open in app editor** on their
  versions page reads a plain Compose file into the builder as the next version, keeping its
  Compose project. Zip bundles uploaded before cannot be opened; import the zip in the builder
  instead (see Files below).
- **Warnings** come back with the save: `plain_text_secret` for env values whose name looks like a
  secret (`*_PASSWORD`, `*_TOKEN`, `*_KEY`, …) and `image_not_pinned`.
- **Update offers:** when a newer tag of a stack's registry image is pushed (or its own tag moves),
  the stack's versions page offers **Update stack to web:1.5**, which saves the next version with that
  image pinned to the offered digest and everything else unchanged. Devices change when it is
  deployed. API: `GET …/artifacts/{id}/stack-updates` (newest image per service, pushed after the
  pinned one; needs `artifact.read` and `image.read`).
- **From the command line:** `meteorcli stack push` saves a version from a Compose file, building and
  pushing its images first ([Push a stack](../registry.md#push-a-stack)).
- **Files (bundles):** a stack can ship files next to its Compose file: configs, html, certificates
  an image does not have. Put `compose.yaml` and every file it uses in one folder, referenced relative to
  `compose.yaml`, and drop the folder (or a `.zip` or `.tar.gz` of it) on the editor's **Files** tab (the first tab; it shows `compose.yaml` and the files as a tree, and a click shows a file) (or with
  **Import .zip or .tar.gz**): it fills the form and YAML, lists the files (text files can be edited
  there, binary files show size and SHA-256) and checks that every `./` path is in the archive.
  There is no per-file path or mount form: the archive says where everything goes. Or let
  `meteorcli stack push` pick up what services mount.
  Services mount them with `./path:/in/container` (field `files` of a service, rendered
  between named volumes and host paths). Stack files are always mounted read-only (`:ro` is
  added; `:rw` is refused) because each version replaces them: keep data a service writes in a
  named volume. For example
  `./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro` or a folder `./html:/usr/share/nginx/html:ro`.
  - Paths are relative to the stack root, `/` between folders, no `..`, no `:` or `\`, at most 255
    characters; `compose.yaml` and the other Compose names are reserved at the root.
  - A `./` mount with no file or folder of that path is refused; a file no service mounts is the
    `unused_file` warning.
  - Limits: `STACK_BUNDLE_MAX_BYTES` (default 20 MiB together), `STACK_BUNDLE_MAX_FILE_BYTES`
    (10 MiB per file), `STACK_BUNDLE_MAX_FILES` (200).
  - A stack with files is stored as one zip (`stack.zip`: `compose.yaml` first, then the files,
    fixed times and modes, so the same stack is always the same bytes). `spec.files` lists each
    file's `path`, `size_bytes` and `sha256`; it is part of the signed deploy spec and cannot be
    overridden. A Deploy sends devices only the artifact's id, checksum and short-lived download
    link, as for any artifact.
  - The agent unpacks the zip into `releases/<id>/` of the project folder, checks every file
    against `spec.files` (nothing extra, no links), then points `compose.yaml` at the new release.
    The release before stays for a rollback; a bundle that fails its checks leaves the running
    version alone. Each version's files have their own paths, so Compose recreates the services
    whose mounted files changed. Agents older than this unpack the zip in place, which still works.
  - **Import:** **Import .zip or .tar.gz** in the builder (`POST …/artifacts/stacks/import`) reads an
    archive with exactly one Compose file at its root (or in one top folder), fills the form, YAML
    and Files, and saves nothing. Paths that leave the archive, absolute paths, links, devices,
    encrypted entries, oversized files and entries that inflate more than 200 times (zip bombs) are
    refused. `.env` files are not shipped by default: the builder offers them as stack variables or
    secrets. `.dockerignore`, `.meteorignore` and OS leftovers (`__MACOSX`, `.DS_Store`) are dropped.
  - A new version made in the builder or by **Update stack** copies unchanged files on the server
    (`{"path": "…", "keep": true}` with `files_from` = the version they come from).
- **Secrets:** `secret_env` lists names whose values are not stored with the stack. Services use
  them as `${DB_PASSWORD}`; each Deploy must give their values (`secrets`, stored encrypted), and the
  agent writes them to the project's root-only `.env.meteorcloud` before `compose up`. A name cannot
  be in both `env` and `secret_env`. In the builder, **Move to secret** on an env value does this.

## systemd units and bundles

**Upload systemd unit** takes either a unit file or a bundle.

- **A unit file** (`camera.service`) for software that is already on the device: `ExecStart=`
  names a program the OS image or an earlier step installed. The upload is checked the way
  the device checks it: UTF-8 text, a `[Service]` section, at most 256 KiB
  (`422 invalid_systemd_artifact` otherwise, for example for a zip uploaded as a unit).
- **A bundle**, a `.zip` or `.tar.gz` with exactly one `.service` file (the unit) and the files it
  runs: a Bash script, a Python app with its packages, a compiled binary, config. The unit may sit
  at the root or in a folder (`systemd/app.service`); one top folder around everything is taken
  off. Every other file keeps its path from the archive root.

Write the unit with paths **relative to the archive**: the upload writes the paths the device
uses. A unit named `firstsystemd.service`:

```
firstsystemd.zip
├── firstsystemd.service
└── bin/firstsystemd.sh
```

```ini
[Unit]
Description=Heartbeat logger
After=network-online.target

[Service]
ExecStart=bin/firstsystemd.sh
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

On the device the files go to a directory only root can write, and the unit runs them from a
path that stays the same between versions:

```
/opt/meteor/apps/<unit name without .service>/
  current -> releases/<id>      the version the unit runs
  releases/<id>/...             this version's files
  releases/<previous>/...       the version before, kept for a rollback
```

so the device installs:

```ini
[Service]
# Added by MeteorCloud: the app's files, a data folder kept between versions, logs.
WorkingDirectory=/opt/meteor/apps/firstsystemd/current
StateDirectory=firstsystemd
Environment=METEOR_APP_DIR=/opt/meteor/apps/firstsystemd/current METEOR_DATA_DIR=/var/lib/firstsystemd PYTHONUNBUFFERED=1
ExecStart=/opt/meteor/apps/firstsystemd/current/bin/firstsystemd.sh
Restart=on-failure
```

What is rewritten, in `[Service]` only:

- the program of every `Exec…=` line (`ExecStart=bin/run.sh`, `ExecStart=./run.sh`, or
  `ExecStart=run.sh` for a file at the root; a bare name that is not in the archive, like
  `python3`, is a command the device looks up as usual);
- an argument of an `Exec…=` line that is a path with a `/` of a file or folder in the archive
  (`ExecStart=/usr/bin/python3 app/main.py`); quoted paths may hold spaces;
- `WorkingDirectory=` and `EnvironmentFile=` (a `-` prefix is kept).

And added after the `[Service]` header, so the unit's own settings win: `WorkingDirectory=` the
app's folder (unless the unit sets one, so `main.py` alone works too), `StateDirectory=<name>`
(unless the unit sets one), and `METEOR_APP_DIR` / `METEOR_DATA_DIR`. A unit that already names
`/opt/meteor/apps/<name>/current/...` is kept as it is and gets the same additions.

**Logs: just print.** What the program prints (`echo`, `print`, stdout and stderr) is its log:
the journal keeps and rotates it, and the device's **Logs** tab shows it (`journalctl -u
<name>.service` on the device). There is no log file or path to set up. The upload option **Keep
what it prints as logs** (on by default; `keep_logs` form field) adds `PYTHONUNBUFFERED=1` so a
Python program's lines show at once; turned off it adds `StandardOutput=null` and
`StandardError=journal` (unless the unit sets them), so only errors are kept. It applies to a zip;
a unit file is stored as it is.

**State: `$METEOR_DATA_DIR`.** Whatever must survive an update (a counter, a database, downloads)
goes in `$METEOR_DATA_DIR` (`/var/lib/<name>`), which the program reads from its environment
(systemd does not expand it inside another `Environment=` value). The app's own folder is
replaced with each version; the data folder is kept until an Uninstall with **Also delete its
data**.

A Python app ships its packages in the bundle (`pip install --target lib -r requirements.txt`,
built for the device's CPU and Python version when a package has compiled parts), so the device
needs no network or pip:

```ini
[Service]
ExecStart=/usr/bin/python3 app.py
Environment=PYTHONPATH=lib
DynamicUser=yes
```

(`PYTHONPATH=lib` is relative to the working directory, the app's folder.) A compiled program is
built for the device's CPU (`GOOS=linux GOARCH=arm64 go build`, say); give the artifact the device
types it runs on so it is not deployed to another CPU.

**Review before upload.** In the console, **Next: review** sends the file to
`POST /api/v1/organizations/{org}/artifacts/systemd/inspect` (`file`, optional `unit_name`;
`artifact.create`), which reads it exactly as an upload would and saves nothing. The dialog shows
the archive as a tree (the unit, executables, sizes), where it goes on the device, the unit the
device installs with rewritten and added lines marked, and every problem; **Upload** is offered
once there are none. The upload checks again.

What the upload checks and does:

- The unit name is `unit_name` in the install defaults if given, else the unit file's name when
  that is a valid unit name, else one made from the artifact's name (`Camera.service` or
  `camera (1).service` named `My Camera` → `my-camera.service`); nobody has to type it.
  A systemd artifact uploaded before this without a unit name gets one the same way at Deploy. It is lowercase
  letters, digits, `.`, `_` and `-`, ends in `.service`, at most 63 characters, never
  `meteorcli*`. It names the bundle's directory, so a Deploy or a new version cannot change it.
- The unit must run something of the bundle, and every path it names in the bundle must be
  there: a typo is refused at upload. A unit that runs a path elsewhere ending like one of the
  bundle's files (`ExecStart=/home/me/app/bin/run.sh`, written on a laptop) gets the line to
  write instead (`ExecStart=bin/run.sh`). It is refused when the unit uses nothing else of the
  bundle; otherwise it is a warning in the review, and the device runs that path as written, so
  fix it before you deploy.
- The unit file the device installs, with the lines MeteorCloud adds, must stay within 256 KiB.
- The spec's file list must fit in one request to the device's helper (512 KiB): with very many
  files or very long paths, pack them into fewer files.
- Executables: a file is unpacked with mode 0755 when the archive says so, when it starts with
  `#!` or is an ELF binary, or when an `Exec…=` line of the unit starts it, so a zip made on
  Windows works too. Everything else is 0644, folders 0755.
- Only regular files: links, devices, absolute paths, `..`, a path that is a file and a folder,
  and two paths that differ only in case are refused, as is a second `.service` file at the root
  (put others in a folder). Limits: `SYSTEMD_BUNDLE_MAX_BYTES` (default 128 MiB unpacked, read into
  memory while checked) and `SYSTEMD_BUNDLE_MAX_FILES` (1000).
- The control plane stores its own zip: the unit at the root, then the files by path with fixed
  times and modes, so the same bundle always has the same SHA-256. The spec's `files` lists each
  file with its size, SHA-256 and `executable`; it is written from the upload, never taken from
  the request (`422 invalid_artifact_spec`).
- An archive with only a unit in it is stored as a unit file.

On the device the root helper checks every unpacked file against the signed `files` (size,
SHA-256, mode; nothing extra, nothing missing, no links) before anything the running version uses
changes, then points `current` at the new release and restarts the unit. A **rollback** points
`current` back at the release before, which is still there (or unpacks it again from the cached
artifact). **Uninstall** stops and removes the unit and `/opt/meteor/apps/<name>`; with **Also
delete its data** it also runs `systemctl clean --what=all`, which removes the unit's
`StateDirectory=`, `CacheDirectory=` and `LogsDirectory=` (a unit without any has nothing to clean,
which is fine). A unit runs as root unless it says
otherwise (`User=`, `DynamicUser=yes`): a systemd deploy can do what root can, as Docker can.

Devices need an agent that reports the deploy feature `systemd_bundle`; older agents are skipped
with "too old for these settings", and so are devices whose agent has not reported its features.

## Storage

The binary is stored in object storage behind the `ObjectStorage` port
(`app/ports/storage.py`). PostgreSQL keeps only metadata: name, version, kind, source, spec,
file name, content type, size, SHA-256 checksum, and the storage key.

Storage keys use IDs, not names, so renames never orphan content:

```text
organizations/{organization_id}/artifacts/{artifact_id}/{file_name}
```

Two adapters exist, selected with `OBJECT_STORAGE_PROVIDER`:

- `s3` (`app/adapters/s3_storage.py`) works with AWS S3 and any S3-compatible
  service: MinIO, Ceph, Cloudflare R2, Google Cloud Storage interoperability
  (`https://storage.googleapis.com` with HMAC keys), and customer storage.
- `filesystem` (`app/adapters/filesystem_storage.py`) stores files under
  `OBJECT_STORAGE_PATH` on a local or shared volume. Writes are atomic.

Local development Compose runs MinIO (profile `minio`,
`bitnamilegacy/minio:2024.12.18-debian-12-r1`): API on port 9000, browser
console on port 9001 (`meteorcloud` / `meteorcloud-dev-secret`). Override the
image with `MINIO_IMAGE` if needed. Production installs do not need MinIO:
Ansible and the Helm chart default to `filesystem`. Upstream MinIO is AGPLv3;
prefer filesystem or cloud S3 in commercial production — see [Licensing](../licensing.md).

| Setting | Default | Notes |
|---------|---------|-------|
| `OBJECT_STORAGE_PROVIDER` | `s3` | `s3` or `filesystem` |
| `OBJECT_STORAGE_PATH` | `/data/artifacts` | `filesystem` only |
| `OBJECT_STORAGE_ENDPOINT_URL` | empty | Empty uses AWS S3; `http://minio:9000` for bundled MinIO |
| `OBJECT_STORAGE_REGION` | `us-east-1` | |
| `OBJECT_STORAGE_BUCKET` | `meteorcloud-artifacts` | |
| `OBJECT_STORAGE_ACCESS_KEY_ID` / `OBJECT_STORAGE_SECRET_ACCESS_KEY` | empty | Empty uses the default AWS credential chain. Keep real values in your secret manager. |
| `OBJECT_STORAGE_AUTO_CREATE_BUCKET` | `true` | Disable when the bucket is provisioned by infrastructure |
| `ARTIFACT_MAX_UPLOAD_BYTES` | 8 GiB | Larger uploads return `413 artifact_too_large` |
| `ARTIFACT_DOWNLOAD_LINK_TTL_SECONDS` | `300` | Lifetime of browser download links |
| `OBJECT_STORAGE_PUBLIC_ENDPOINT_URL` | empty | Endpoint devices download from. Not needed for AWS S3. For GCS or R2 set it to the endpoint; for MinIO, the address devices reach it at |
| `ARTIFACT_DOWNLOAD_REDIRECT` | `true` | Let agents download straight from S3-compatible storage (see below) |
| `ARTIFACT_DOWNLOAD_URL_TTL_SECONDS` | `900` | Lifetime of a device's presigned download URL (60 s to 7 days) |

## Uniqueness

The combination of device type, kind, name, and version is unique per
organization (case-insensitive). Uploading it again, or making a new version with a version
that exists, returns `409 artifact_exists`; use another version instead.

## API

Reading requires organization membership. Uploading, changing and deleting need
`artifact.create` / `artifact.update` / `artifact.delete` (owner, admin, developer).
Publishing an OS image (`published`, at upload or with `PATCH`) also needs
`artifact.publish`: **owner** or **admin** only.

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/api/v1/organizations/{org}/artifacts` | Filters: `kind`, `source`, `device_type_id`, `version` (substring; with `version_exact=true` an exact, case-insensitive match), `search`, `name` (exact, case-insensitive), `page`, `page_size`. Each item has `deployment_count` and `device_count` |
| `GET` | `/api/v1/organizations/{org}/artifacts/packages` | One item per kind and name: `latest` (newest upload), `version_count` (versions that match the filters), `all_version_count` (every version, filters or not: what `DELETE …/artifacts/{id}?all_versions=true` removes; a plain `DELETE` removes one version), `device_count`. Filters: `kind`, `device_type_id`, `search` (name), `name` (exact, case-insensitive), `page`, `page_size` |
| `POST` | `/api/v1/organizations/{org}/artifacts` | `multipart/form-data`: `file`, `name`, `version`, `kind` (default `os_image`), `spec` (JSON object; `systemd` only here). Kind `docker_compose` is refused (`422 use_stack_builder`): save a [stack](#stacks), optional `device_type_ids` (repeat the field, or separate IDs with commas; `device_type_id` is still accepted), `description`, `metadata` (JSON string), `published` (OS images only) |
| `GET` | `/api/v1/organizations/{org}/artifacts/{id}` | |
| `POST` | `/api/v1/organizations/{org}/artifacts/images` | JSON `{"image": "nginx:1.27", "name": "...", "version": "...", "image_digest": "sha256:...", "spec": {...}, "device_type_ids": [...], "description": "..."}`: a `docker` artifact with source `external_image`. Name and version default to the repository and tag. The digest comes from `image@sha256:…`, from `image_digest`, or is looked up anonymously in a public registry (`RELEASE_RESOLVE_IMAGE_DIGESTS`); when that fails it stays pinned by tag unless `RELEASE_REQUIRE_IMAGE_DIGESTS` refuses it (`422 image_digest_unresolved`). Images of this platform's registry are refused (`422 use_registry_push`): a push makes those |
| `POST` | `/api/v1/organizations/{org}/artifacts/stacks` | JSON `{"name": "camera-stack", "version": "3", "services": [...], "env": {...}, "project_name": "...", "health_check": {...}, "device_type_ids": [...], "description": "...", "files": [{"path": "nginx/nginx.conf", "content_base64": "..."}, {"path": "html/logo.png", "keep": true}], "files_from": "<version id>", "page": {...}}`: save a [stack](#stacks) version. Returns `artifact`, the rendered `compose` and `warnings`. Needs `artifact.create` (and `image.read` for registry images); audited as `artifact.stack_save` |
| `POST` | `/api/v1/organizations/{org}/artifacts/stacks/preview` | Same body: validates and returns `spec`, `compose` and `warnings` without saving or contacting a registry |
| `POST` | `/api/v1/organizations/{org}/artifacts/stacks/import` | `multipart/form-data` `file`: a `.zip` or `.tar.gz` with a Compose file. Returns `compose_file`, `compose` (text), `files` (`path`, `size_bytes`, `sha256`, `text` for small UTF-8 files, `content_base64`), `env_files` and `warnings`; saves nothing (`422 invalid_stack_bundle` for a refused archive). Needs `artifact.create` |
| `GET` | `/api/v1/organizations/{org}/artifacts/{id}/stack-files` | The files a stack version ships (`path`, `size_bytes`, `sha256`, `text` for small UTF-8 files). Needs `artifact.read` |
| `GET` | `/api/v1/organizations/{org}/artifacts/{id}/page` | The [README, icon and settings](#readme-icon-and-settings) of a version: `summary`, `readme`, `icon` (SVG text), `web` (`port`, `service`), `settings` (`name`, `label`, `type`, `help`, `required`, `default`, `options`). Needs `artifact.read` |
| `PUT` | `/api/v1/organizations/{org}/artifacts/{id}/page` | Same body, replaces them. `422 invalid_app_page` when a setting does not fit the artifact (no service uses the variable, a password that has a readable value). Needs `artifact.update` |
| `POST` | `/api/v1/organizations/{org}/artifacts/{id}/versions` | JSON `{"version": "1.4.1", "spec": {...}, "device_type_ids": [...], "description": "..."}`: new version with the same content, nothing uploaded. Needs `artifact.create` |
| `PATCH` | `/api/v1/organizations/{org}/artifacts/{id}` | JSON `{"published": true}`: show or hide an OS image in [Meteor Imager](#meteor-imager-public-os-images). `{"device_type_ids": [...]}`: change the device types |
| `GET` | `/api/v1/organizations/{org}/artifacts/{id}/devices` | Devices with **any** version of this artifact installed: device, version, workload, and the Deploy it came with, newest Deploy first. Group-scoped members see their groups only |
| `POST` | `/api/v1/organizations/{org}/artifacts/{id}/prune` | JSON `{"keep": N, "dry_run": true}`: deletes versions older than the newest `N` of this artifact, except deployed versions and OS images shown in Meteor Imager (listed in `kept` with the reason). `dry_run` (the default) only lists what would happen. Send the preview's ids as `expected_ids` with `dry_run: false` to delete exactly those: when they changed since (a new upload, a Deploy, a publish) nothing is deleted (`409 prune_preview_changed`). Needs `artifact.delete`; audited as `artifact.prune` |
| `DELETE` | `/api/v1/organizations/{org}/artifacts/{id}` | Removes the row, then the stored object (files only, and only when no other version shares it). `409 artifact_in_use` once a Deploy installed it: deployed versions are kept for the deploy history and rollbacks |
| `DELETE` | `/api/v1/organizations/{org}/artifacts/{id}?all_versions=true` | Deletes the whole artifact: every version with the same kind and name, and their stored objects (unless another artifact shares one). All or nothing: `409 artifact_in_use`, naming the versions, when any was deployed. With `expected_count` (the number of versions the user confirmed), nothing is deleted when another number exists now (`409 artifact_versions_changed`); the console always sends it. Registry images stay in the registry, and a new push makes the artifact again. In the console: the delete button on each row of **Software → Artifacts**. Needs `artifact.delete`; audited as `artifact.delete` with `deleted_versions` |
| `GET` | `/api/v1/organizations/{org}/artifacts/{id}/download` | Bearer auth; streams the file |
| `POST` | `/api/v1/organizations/{org}/artifacts/{id}/download-link` | Returns `url` and a short-lived `ticket` for browser downloads |
| `POST` | `/api/v1/organizations/{org}/artifacts/{id}/download` | Form field `ticket`, no auth header. The ticket is bound to user, organization, and artifact, and membership is re-checked. It travels in the body so it never appears in URLs or request logs |

Kinds: `docker`, `docker_compose`, `systemd`, `os_update` (an A/B OS update, see
[OS updates](os-updates.md)), `os_image` (a flashable disk image).
The field was called `type` before; the API and console now use `kind` only.

File downloads include `Content-Length`, `Content-Disposition`, and
`X-Checksum-SHA256` headers.

## Device downloads

Devices fetch an artifact with `GET /api/v1/agent/artifacts/{id}/download`, and only while it
is in their desired software. With S3-compatible storage the bytes do not have to pass through
the API:

1. An agent that can follow the redirect sends `X-Meteorcli-Redirect: 1` (meteorcli releases after this change).
2. The API checks the device may have the artifact, then answers `302` with a presigned URL
   that is valid for `ARTIFACT_DOWNLOAD_URL_TTL_SECONDS`. The redirect carries
   `X-Checksum-SHA256`.
3. The agent downloads from the bucket **without** its device token and checks the bytes
   against that checksum. A redirect without a checksum, or from HTTPS to plain HTTP, is
   refused.

The content is streamed through the API instead when:

- storage is `filesystem`
- the S3 endpoint is custom and `OBJECT_STORAGE_PUBLIC_ENDPOINT_URL` is empty (a private MinIO,
  for example)
- `ARTIFACT_DOWNLOAD_REDIRECT=false`
- the agent is older and does not send the header

`meteorcloud_agent_artifact_downloads_total{mode="redirect"|"stream"}` counts both. A CDN in
front of the bucket works as long as it passes the signed query string through to the bucket.

## Meteor Imager (public OS images)

[Meteor Imager](https://github.com/meteor-edge/meteor-imager) is a desktop and CLI tool
that writes an OS image to an SD card and adds Wi-Fi and enrollment settings to its boot
partition. It lists and downloads images **without signing in**, so only OS images an
owner or admin marked **Show in Meteor Imager** (`published`) are served. The imager asks
for the MeteorCloud domain, enrollment API key and Wi-Fi after the image is chosen and
writes them to the card; it never sends them to these routes.

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/api/v1/os-images` | No auth. Published OS images of every organization on this server, newest first: `id`, `name`, `version`, `description`, `device_type` (name of the first type), `device_types` (`id`, `name`, `slug` of each), `file_name`, `size_bytes`, `checksum_sha256`, `download_url` |
| `GET` | `/api/v1/os-images/{id}/download` | No auth. Streams the image from storage (MinIO, S3 or filesystem) with `Content-Length` and `X-Checksum-SHA256`. Unpublished or unknown IDs return 404 |

Both routes are rate-limited per source IP: `PUBLIC_OS_IMAGE_RATE_LIMIT_REQUESTS`
(default 60) per `PUBLIC_OS_IMAGE_RATE_LIMIT_WINDOW_SECONDS` (default 60).

Publish only images that are safe to share: anyone who can reach the server can download
them. On a multi-organization server every organization's published images appear in one
list (organization IDs are not shown). Only `os_image` artifacts can be published; the
database enforces it.

### Your own OS image (Docker and meteorcli preinstalled)

1. Write a plain OS (for example Raspberry Pi OS Lite Bookworm), boot it and install Docker,
   packages and `meteorcli`. Do not enroll it.
2. On the device: `sudo bash meteorcli-prepare-image.sh` (agent release asset). It installs
   first boot and removes the device's identity, Wi-Fi, SSH host keys and machine-id, then
   powers off. Details: [first-boot README](../../src/device-plane/agent-go/packaging/firstboot/README.md#build-an-os-image-golden-image).
3. Back up the card with Meteor Imager (**Back up a card**, or
   `meteor-imager backup --device /dev/sdX --out golden.img.gz`). The root filesystem is
   shrunk so the image fits smaller cards.
4. Upload the file here as an `os_image` with **Show in Meteor Imager**.
5. Write cards with Meteor Imager: OS settings and MeteorCloud enrollment are optional. On Linux
   the imager extends the root partition to the card and grows the filesystem when `e2fsprogs`
   is installed, and leaves `meteor-expand-rootfs` on the boot partition so first boot can finish
   the grow if write-time resize could not. Each enrolled device gets new host keys and sends a
   token request that shows up under pending enrollments for approval.

## Installing on devices

What the device does with each workload kind ([Deploy](../meteorcli-go.md#deploy)):

| Kind | Content | Spec |
|------|---------|------|
| `systemd` | a unit file, or a [bundle](#systemd-units-and-bundles): a zip with the unit and the files it runs | `unit_name` (required), `start` (default true); `files` for a bundle (written by the control plane) |
| `docker` | an image (registry or external) or a `docker save` tarball | `container_name` (default: the artifact's name), `ports`, `env`, `volumes`, `resources`, `command` |
| `docker_compose` | a compose file written from the stack's `services`, or a zip of it with the stack's files (older artifacts: an uploaded YAML or zip) | `project_name` (default: the artifact's name), optional `env`, `registry_images` |

Every kind also takes an optional `health_check`: devices wait for the update to be healthy
and roll back to what they ran before if it is not. See [automatic rollback](rollback.md).

- **systemd**: the agent's root helper installs the unit under `/etc/systemd/system`, then
  `daemon-reload` / `enable` / `restart` when `start` is true. A bundle's files are unpacked
  first, into `/opt/meteor/apps/<name>/releases/<id>`, and `/opt/meteor/apps/<name>/current` is
  pointed at them ([systemd units and bundles](#systemd-units-and-bundles)).
- **docker**: `docker load` a tarball, or pull the image by digest, then `docker run`.
  External images are resolved to their digest when the artifact is created
  (`RELEASE_RESOLVE_IMAGE_DIGESTS=false` turns the lookup off;
  `RELEASE_REQUIRE_IMAGE_DIGESTS=true` refuses images that cannot be pinned). Devices run
  `image@sha256:…`, so every device gets the same bytes even if the tag moves. Registry images
  come from the organization's own [registry](../registry.md#deploy-to-devices).
- **docker_compose**: materialize the YAML/zip and `docker compose up -d`. List the images that
  are in the organization's registry in `registry_images` (`["web:1.0"]`) and use their full
  names in the compose file (`registry.example.com/<org>/web:1.0`). They are pinned to their
  digests when the Deploy is created; the device pulls those digests before `compose up`. Do
  not set `pull_policy: always` on them: Compose itself is not signed in.

## Limitations

- Uploads pass through the control plane, which spools them to temporary disk
  before streaming them to storage. Very large images may later move to
  presigned direct-to-storage uploads.
- Deleting an organization removes artifact rows, but not their stored objects.
- Container images pushed to the [container registry](../registry.md) are artifact versions too,
  but their content stays in the registry (same storage choice, its own objects). An image
  artifact has no install defaults until you make a **new version with changed settings**, or
  give settings with the Deploy (`overrides`).
- `external_image` artifacts are created through the API only (no console form yet).

## UI

- **Artifacts** in the organization menu lists each artifact once: kind, latest version, number
  of versions, how many devices run it, and a **New version** button. Filters: kind, device type,
  name.
- Clicking an artifact opens its **versions** page (`/artifacts/{kind}/{name}`): every version
  newest first, with its [README, icon and settings](#readme-icon-and-settings), the latest marked, **Running on** per version, **Upload new version**, and
  **New version with changed settings** on each row. Image artifacts show their image reference
  and digest. `?version=` shows one version.
- Uploading a `systemd` artifact takes a `.service` file or a bundle (`.zip`, `.tar.gz`) and offers an
  optional **Install defaults (JSON)** field: the artifact's spec.
- **Clean up old versions** on the versions page keeps the newest N (5 by default): the dialog lists
  which versions go and which stay (deployed, or shown in Meteor Imager) before anything is deleted.
- Each `systemd`, `docker` and `docker_compose` version has a **Deploy** button (opens the Deploy
  wizard with that version) and a **Deploys** column linking to the Deploys that installed it.
  A deployed version cannot be deleted.
- The **Meteor Imager** column (OS images) and the upload checkbox **Show in Meteor
  Imager** control which images the public list serves.
- **Devices → Device Types → (type) → Artifacts** shows a device type's OS images
  and other artifacts, with upload, download, and delete.
