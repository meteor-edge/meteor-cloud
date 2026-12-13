# Console (React, TypeScript, Vite)

- Talks only to the control-plane HTTP API, through `src/api/`. Never call the data plane or import device code. Production uses same-origin (`window.location.origin`).
- Server state goes through TanStack Query. Reuse what's in `src/components/` before adding new building blocks.
- Tests: `make console-test`, or `npx vitest run <file>` here. Lint: `npm run lint`. Format: `npm run format` (Prettier, `src/` only).
- `npm run build` runs `tsc -b`, so type errors fail the build: run it after non-trivial changes.
- For UI changes, check the page in a browser too (`make dev`, open http://localhost:5173, not 127.0.0.1).
