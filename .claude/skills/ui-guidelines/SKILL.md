---
name: ui-guidelines
description: Rules for user-friendly console UI in MeteorCloud. Use whenever a change adds or changes a page, table, list, form, picker, dialog or status display under console/src, before writing the JSX.
---

# Console UI guidelines

MeteorCloud users run fleets of hundreds or thousands of devices. A screen should answer "what is this, is it OK, what can I do" at a glance, and keep the rest one click away.

## Pick from long lists

- Never put devices (or anything that grows with the fleet: apps, Deploys, artifacts) in a `<select>` or a fixed checkbox list. Use `DevicePicker` (`console/src/components/fleet/DevicePicker.tsx`): server search, status filter, 50 per page, chosen devices as chips. `single` picks one; `compact` keeps the list closed in filter bars.
- `<select>` is fine for short fixed sets: enums, device types, groups, time ranges.
- Search on the server (`search` param), not over the first page in the browser.

## One row, one line

- A table row shows only what the user needs to decide: name, short version, one status, actions. Everything else (errors in full, report times, IDs, digests, Deploy links) goes in a `title` tooltip or on the detail page.
- One status per row. Show the rollout state (`Pending`, `Updating (40%)`, `Failed`) while it is not in sync, else health. Do not show "In sync" next to "Healthy".
- Short versions: drop build metadata after `+` (`2.5.13-1+62fac28a43` → `v2.5.13-1`) and do not double a leading `v`. Image digests: drop `@sha256:…`.
- Open-app links are an icon next to the name, with the hostname as screen reader text.

## Long text

- Never let names, paths, images, mounts, ports or errors wrap into several lines. Use `truncate` (needs `min-w-0` on flex children and `max-w-0` or `table-fixed` on table cells) and put the whole text in `title`.
- `break-all` / `break-words` only for text the user must read in full, such as a URL on its own detail page.

## Progressive disclosure

- Lead with a few key facts. Put rarely needed detail (Docker storage, volumes, networks, images, raw specs) in a closed `<details>` with a summary that says what is inside and how many (`Volumes (3)`).
- Do not show the same data twice on one page (a summary table and a card for each row). With one item, show the card alone.

## Words

- Plain, short labels: "App", "Version", "Status". Name actions by what they do ("View logs", "Update to 2.1").
- Empty states say what to do next and offer the button.
- Status colours come from the tokens: `aurora` good, `ember` bad, `muted` neutral. Pair colour with text or an icon.

## Check it

- Write the test against what the user sees (roles, names, `title`), not class names.
- Look at the page in a browser in dark and light theme, with long names and many rows. A screenshot of a list with 3 short items proves little.
