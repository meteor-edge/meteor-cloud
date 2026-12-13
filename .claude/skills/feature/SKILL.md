---
name: feature
description: "Work on one feature from spec to merged PR: /feature load <spec or description>, start, review, explain, complete. Keeps a spec per feature so decisions survive /clear and parallel worktrees."
disable-model-invocation: true
argument-hint: "load <spec or description> | start | review | explain | complete [slug]"
---

# Feature workflow

Arguments: `$ARGUMENTS`. The first word is the action. Without one, show the current feature's status and the actions below.

## Where specs live

One file per feature: `.claude/features/<slug>.md` in the **main checkout** (gitignored, so specs are never committed). Every worktree uses the same folder:

```bash
FEATURES="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/.claude/features"
```

Find the current feature by its `Branch:` line matching `git branch --show-current`. If none matches and a slug was not given, list the specs and ask which one.

Spec layout:

```markdown
# <Title>
Slug: <slug> · Branch: claude/<slug> · Worktree: <path> · PR: <number or ->
Status: draft | in progress | in review | merged

## Goal
## Decisions          (with the reason; add to this as the user decides things)
## Acceptance criteria (checkable items)
## Test plan          (make targets; Pi test via /pi-agent-test; k3d or AWS e2e via /e2e-aws)
## Open questions
## Log                (dated one-liners: what was done, what is left)
```

Update the spec whenever the user makes a decision or a step finishes. Read it at the start of any session that works on the feature.

## load <spec or description>

1. The argument is a file path, an issue (`#123`, read it with `gh issue view -R meteor-edge/meteor-cloud`) or inline text.
2. Read the code the feature touches, enough to write concrete acceptance criteria and a test plan. Follow AGENTS.md for which tests apply.
3. Ask the user about anything that changes the design. Put the rest under Open questions.
4. Write the spec with Status `draft` and show a summary.

## start

1. `git fetch upstream`. Branch from `upstream/master` (local `master` may lag): `git worktree add ../metero-cloud-<slug> -b claude/<slug> upstream/master`, unless the user wants to work in the current checkout.
2. Record branch and worktree in the spec, Status `in progress`.
3. Implement in small steps against the acceptance criteria, ticking them off in the spec.

## review

1. Compare `git diff upstream/master...HEAD` with each acceptance criterion: met, partly, or not.
2. Run the test plan's automated tests. Report exactly what ran, what passed and what did not run.
3. Check AGENTS.md Quality rules: tests added for behaviour changes, matching `docs/` page updated, no secrets, HTTP/MQTT compatibility. Run `/license-check` if a third-party component was added or changed.
4. Suggest the user runs `/code-review` for bugs; don't repeat that review here.
5. Write the result to the spec's Log and list what is left.

## explain

Write what changed and why, from the spec's Decisions and the diff:
- a PR description (summary, decisions, how it was tested, what was not tested), saved in the spec under `## PR description`
- updates to the matching `docs/` pages, if operators or users see the change

## complete

1. Run `review` first if the spec has no review since the last commit. Stop and ask if criteria are unmet or tests fail.
2. Commit (ask first), merge `upstream/master` if behind (no rebase, no force-push), push to `origin`.
3. Open the PR on upstream from the fork: `gh pr create -R meteor-edge/meteor-cloud --head <fork-owner>:<branch>` with the PR description from `explain`. The fork owner is the owner in `git remote get-url origin`. Record the PR number, Status `in review`.
4. Never merge the PR. Tell the user they can type `/ship` or `/steward` to watch it.
5. When the PR is merged (check with `gh pr view`): set Status `merged`, move the spec to `.claude/features/done/`, suggest `/capture-lesson`, and offer to remove the worktree.
