## What and why

<!-- One or two sentences. Link the workstream (project/workstreams/...) or issue it closes. -->

## Agent

- Agent: <!-- e.g. claude, codex, human -->
- Branch / worktree: <!-- agent/<name>/<topic> -->
- Paths touched outside the workstream's scope: <!-- none, or which and why -->
- Tested on the ThinkPad: <!-- no, or: lock taken, commands, Wayland result, anything changed and undone -->

## How it was tested

<!-- Commands run and where: CI only, or on Sergio's machine (see project/MACHINE.md). -->

## Checklist

- [ ] `scripts/check.sh` passes, and I ran the change itself (`.claude/skills/verify/SKILL.md`). CI runs the rest of `make ci`.
- [ ] Tests cover the change, offline: fake provider, synthetic frames, no network, no real input.
- [ ] No new dependency, or it is pinned to an exact version and the reason is in the PR.
- [ ] No new network endpoint, telemetry or hosted service; anything local listens on loopback only.
- [ ] Safety rules hold: dry run by default, Esc twice stops everything, secure text fields are never read,
      sends, deletes, purchases, payments and credentials still ask first.
- [ ] Docs updated for anything a user or contributor will notice (README, AGENTS.md, project/).
