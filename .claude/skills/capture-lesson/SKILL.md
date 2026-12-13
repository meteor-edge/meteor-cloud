---
name: capture-lesson
description: Record what this session taught about working in the repo (a mistake an agent made, a trap, a missing step) in the narrowest durable place. Also suggests deleting instructions that are stale.
disable-model-invocation: true
---

# Capture a lesson

The goal is better agent instructions with **fewer** lines. Each line in an `AGENTS.md` costs context in every session.

## 1. Find candidates

Go back over this session and look for:
- corrections the user had to make
- commands that failed before the right one was found
- facts that took a long search to establish
- checks that caught a bug late

Skip anything that is already written down, or that only mattered for this one task.

## 2. Pick the place for each one

| Kind | Place |
|---|---|
| Can be enforced by a test, linter, CI step or hook | Add that check instead of prose |
| Rule for the whole repo | `AGENTS.md` |
| Rule for one folder | that folder's `AGENTS.md` (create it with a `CLAUDE.md` containing `@AGENTS.md`) |
| A procedure of several steps | a skill in `.claude/skills/` (new or existing) |
| How the product works, for people | the matching page in `docs/` |
| Personal or lab-specific (IPs, accounts, zone IDs, which board is where) | the user's own memory, never the repo |

Write each entry as one short rule with its reason, and a link instead of copied text.

## 3. Prune

Read the files you would touch. List lines that are no longer true (for example code that was removed or a migration that is finished), or that repeat what a linked doc says.

## 4. Propose, then edit

Show the user a short list: each change, where it goes and why, and what to delete. Edit only what they approve. Commit only when they ask.
