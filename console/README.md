# MeteorCloud operator console

React UI for fleet, organizations, and the MQTT test page. The browser talks
**only** to the control-plane API (`VITE_API_BASE_URL`). It never calls the
data-plane host. **Documentation** opens the console's own `/docs` page: the repository's
`docs/` folder, starting at `docs/README.md`, with a page list, links between pages and
search. Set `VITE_DOCS_BASE_URL` to link another docs site instead. Image builds need the
`docs` build context: `docker build --build-context docs=docs console` (compose:
`additional_contexts`).

## Stack

- React + TypeScript
- Vite
- Tailwind CSS
- TanStack Query
- React Router
- shadcn-style UI primitives

## Local development

```bash
# From the MeteorCloud repository root:
make install-console
make dev-console

# Or run Vite directly:
cd console
npm install
npm run dev
```
