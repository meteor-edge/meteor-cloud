@AGENTS.md

## Claude Code

- Folders with their own rules have a `CLAUDE.md` that loads when you work there.
- Project skills live in `.claude/skills/`. Shared settings and hooks: `.claude/settings.json`. Personal ones: `.claude/settings.local.json` (git-ignored).
- Before pushing, run `/code-review high`. Also run `/security-review` when the change touches auth, enrollment, certificates, signing or the agent updater.
- After a task that taught something, `/capture-lesson` records it in the right place.
