# Console (React, TypeScript, Vite)

- Talks only to the control-plane HTTP API, through `src/api/`. Never call the data plane or import device code. Production uses same-origin (`window.location.origin`).
- Server state goes through TanStack Query. Reuse what's in `src/components/` before adding new building blocks.
- While data loads, show `Loading` or, in a table, `LoadingRow` (`src/components/ui/loading.tsx`). Say a list is empty only once it has loaded.
- Tests: `make console-test`, or `npx vitest run <file>` here. Lint: `npm run lint`. Format: `npm run format` (Prettier, `src/` only).
- `npm run build` runs `tsc -b`, so type errors fail the build: run it after non-trivial changes.
- Follow the `ui-guidelines` skill (`.claude/skills/ui-guidelines/`) for any page, list, picker or table. Never list devices in a `<select>`: use `DevicePicker`.
- For UI changes, check the page in a browser too (`make dev`, open http://localhost:5173, not 127.0.0.1).
