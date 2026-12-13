---
name: license-check
description: Check the license of a third-party component before it is added, upgraded, pinned or enabled, and record it in docs/licensing.md. Components include container images, Go, Python and npm libraries, MQTT brokers, databases, object stores and observability tools. Use it when a change touches go.mod, pyproject.toml, package.json, requirements files, Dockerfiles, Compose files, Helm values or Ansible roles in a way that brings in or upgrades a third-party component, or when the user asks whether a component may be used.
---

# License check

MeteorCloud is installed by other companies, so production defaults must be permissively licensed. The rules are in `AGENTS.md` (Third-party licensing). The inventory is `docs/licensing.md`.

## 1. List what changes

```bash
base=$(git merge-base HEAD upstream/master 2>/dev/null || git merge-base HEAD master)
git diff "$base" -- '*go.mod' '*pyproject.toml' '*package.json' '*requirements*.txt' \
  '*Dockerfile*' 'deploy/' 'infrastructure/'
```

Cover direct dependencies and images only. For npm and Python, skip transitive packages unless one has a copyleft or source-available license.

## 2. Look up each license (don't guess)

- Read the LICENSE file **at that version or tag** from the project's own repository, or the registry metadata (pkg.go.dev, PyPI, npmjs, the image's source repository).
- Look for license changes between versions: BSL, SSPL, RSAL or a new EULA often appear in newer releases. Known cases: Redis after 7.2, EMQX after 5.8.6, the official VerneMQ images, MinIO (AGPL).
- An image has two layers: the software's license and the base image's. Name both if they differ.

## 3. Decide and report

Put this in your reply under a visible **LICENSING RISK** heading (or "Licensing: no risk" when all rows are `Yes`):

| Component | Version | License (link) | Production OK | Risk | Action |
|---|---|---|---|---|---|

Production OK is one of: `Yes` | `Yes, with limits` | `No (as default)` | `Only with commercial license`.

If any row is not `Yes`, **ask the user before** making it a default install, a public URL or a console feature.

## 4. Update the inventory

Add or edit the row in the "Production OK" table of `docs/licensing.md`. Match the columns and tone of the rows around it, and say where the component is used and whether it is shipped, run by the operator or only used in tests.
