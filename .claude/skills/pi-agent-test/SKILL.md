---
name: pi-agent-test
description: Test device agent (meteorcli, src/device-plane/agent-go) changes on a real Raspberry Pi. It asks for the Pi's IP, user and password, records the version the Pi runs now, runs the Go tests, installs a dev build on the Pi and checks the changed behaviour there. Use it whenever a change touches src/device-plane/agent-go (agent, helper, updater, OS updates, packaging), when the user asks to try, check or verify an agent change "on the Pi", "on the device" or "on hardware", or when an agent fix is finished and has only been tested in unit tests or containers.
---

# Test a device agent change on a Pi

Unit tests and the systemd container test (`test/systemd/run.sh`) don't cover real boards:
Pi camera devices, Mender A/B slots, the real network and real systemd. This skill puts a dev
build of `meteorcli` on a Pi the user names and checks that the change does what it should there.

Paths below are relative to `src/device-plane/agent-go` unless they start with `.claude/`.

## 1. See what changed

```bash
cd src/device-plane/agent-go
base=$(git merge-base HEAD upstream/master 2>/dev/null || git merge-base HEAD master)
git diff --stat "$base" -- .        # committed on this branch
git status --short -- .             # not committed yet
```

Read the diff and write a short **test plan**: which behaviour changed, what you'll run on
the Pi to see it, and what result means it works. Use concrete commands and expected output,
for example "`meteorcli os status` prints `phase: committed`". Test plans derived from the diff
catch far more than "the service is running".

If nothing under `agent-go` changed, say so and ask what to test.

## 2. Ask for the Pi

Ask the user in one message for:
- **IP address** of the Pi
- **SSH user** (often `pi`)
- **Password**. Say it's used only for this session's SSH and sudo, and is not saved to files,
  memory or commits. If they use an SSH key, they can say "key" instead.

Don't reuse addresses from notes or earlier sessions without asking: the lab Pis change
(reflashed, re-enrolled, other boards).

Then export them for every call to `.claude/skills/pi-agent-test/scripts/pi.sh`. The script
keeps one shared SSH connection open for 15 minutes, so the password goes over only once:

```bash
export PI_HOST=<ip> PI_USER=<user> PI_PASSWORD='<password>'   # skip PI_PASSWORD for keys
PI=.claude/skills/pi-agent-test/scripts/pi.sh                 # from the repo root
$PI check
```

Never put the password in a file, a commit, a memory note or your summary. If `check` fails with
"REMOTE HOST IDENTIFICATION HAS CHANGED", the Pi was probably reflashed. Ask the user before
running `ssh-keygen -R <ip>`.

## 3. Record what the Pi runs now

```bash
$PI run 'meteorcli --version; uname -m; cat /etc/os-release | head -2'
$PI run 'systemctl is-active meteorcli meteorcli-helper.socket; systemctl is-enabled meteorcli-os-guard 2>/dev/null || true'
$PI sudo 'meteorcli config --show'
$PI sudo 'journalctl -u meteorcli -n 20 --no-pager'
```

Keep these as the **before** state. Note:
- `uname -m` picks the binary: `aarch64` → `meteorcli-linux-arm64`, `armv6l`/`armv7l` → `meteorcli-linux-armv6`.
- If `meteorcli-os-guard` is enabled, it's a Mender A/B image. `/usr/local` is shared by both
  slots, so the new binary is used in both.
- If the service is already failing before you change anything, tell the user. Don't treat that
  failure as caused by the change.

## 4. Run the tests locally first

```bash
go vet ./... && go test ./...
```

If Go isn't installed, run them in `docker run --rm -v "$PWD":/src -w /src golang:1.24 ...`.
Stop and fix failures before touching the Pi. A broken build on the device costs more time.

## 5. Build a dev version

Version: `<VERSION file>-dev.<N>`, for example `0.5.0-dev.3`. Pick N above any `-dev.N` the Pi
already runs. A `-dev` version sorts *below* the real release with the same number, so later
real releases still count as newer and the Pi can update back to them.

```bash
v="$(cat VERSION)-dev.N"
scripts/build.sh /tmp/claude-agent-build "$v"
```

## 6. Install it on the Pi

Pick the method from what the diff touches:

**Binary swap** (default: agent, helper, CLI and OS-update code). Fast, and keeps a backup:

```bash
old=$($PI run 'meteorcli --version' | awk '{print $NF}')
$PI put /tmp/claude-agent-build/meteorcli-linux-arm64 /tmp/meteorcli.new
$PI sudo "mkdir -p /var/backups && cp /usr/local/bin/meteorcli /var/backups/meteorcli-$old \
  && install -m 0755 /tmp/meteorcli.new /usr/local/bin/meteorcli && rm /tmp/meteorcli.new \
  && systemctl restart meteorcli-helper.socket meteorcli"
```

**Signed update** (when `internal/update/`, `tools/release/` or `scripts/dist.sh` changed:
then the updater itself is what's being tested). The release has to be signed with the key at
`~/.config/meteorcloud/meteorcli-release-signing.key`, or the Pi refuses it:

```bash
lan=$(ip route get 1.1.1.1 | awk '{for(i=1;i<NF;i++) if($i=="src") print $(i+1)}')
METEORCLI_RELEASE_SIGNING_KEY="$(cat ~/.config/meteorcloud/meteorcli-release-signing.key)" \
  scripts/dist.sh /tmp/claude-agent-dist "$v" "http://$lan:8765"
python3 -m http.server 8765 --bind "$lan" -d /tmp/claude-agent-dist   # run in the background
$PI sudo "meteorcli config --release-url http://$lan:8765"
```

Then trigger the update. Either ask the user to press **Update agent** on the device page, or
call `POST /api/v1/devices/{id}/actions/update-agent` on the dev backend (login is rate limited,
so log in once). Stop the http.server you started when you're done.

**Packaging** changes (`packaging/`: systemd units, tmpfiles.d, sudoers.d, sysusers.d) aren't
installed by either method. Copy the changed files to their place on the Pi
(`/etc/systemd/system/`, `/usr/lib/tmpfiles.d/`, ...), then run `systemctl daemon-reload` and
`systemd-tmpfiles --create`, or re-run the installer from the dist folder. Say which you did.

## 7. Check it

1. **Version and health:** `meteorcli --version` shows `$v`. `systemctl is-active meteorcli` is
   `active` and stays active (check again after about 30 s, because a crash loop looks active at
   first). `journalctl -u meteorcli --since '-2 min'` has no new errors and shows it connected.
2. **The change itself:** run the test plan from step 1 on the Pi and keep the real output as
   evidence. If part of the plan can only be checked in the console, ask the user to look and
   say exactly what they should see.
3. **Portal:** the device should report the new agent version. If heartbeats get HTTP 500, the
   dev backend's database is probably behind the checked-out branch: run
   `docker exec meteorcloud-backend-1 alembic upgrade head`.

If something fails, read the journal before changing code. Then fix, rebuild with the next
`-dev.N` and install again.

## 8. Report

Finish with:

| | Before | After |
|---|---|---|
| Version | … | … |
| meteorcli service | … | … |

Then list:
- **Tests:** go test / vet result.
- **What was checked on the Pi:** each item from the plan with pass or fail and the evidence
  (one line of output each).
- **Left on the Pi:** the dev version, and anything else that's different, like the release URL
  or copied unit files.
- **To restore:** for example
  `sudo install -m 0755 /var/backups/meteorcli-<old> /usr/local/bin/meteorcli && sudo systemctl restart meteorcli`
  and `sudo meteorcli config --release-url default`.

Don't restore on your own: the user may want to keep testing. Offer it. Run `$PI close` at the end.
