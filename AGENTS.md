# AGENTS.md

Instructions for any coding agent (Claude Code, Codex, Copilot, Cursor, ...) working in this
repository. Humans: this is also the fastest way in. `CLAUDE.md` imports this file.

## What we are building

**cachivache** is Sergio's Linux-first fork of [Freefall](https://github.com/walidboulanouar/freefall)
(MIT). The end goal is a voice assistant that understands Sergio, controls his Linux computer
(apps, Bluetooth, audio, tasks), and works as a live camera dressing assistant: it gives outfit
feedback, shops online for him, picks outfits and renders the clothes on him.

Read `project/GOAL.md` for the goal and `project/ROADMAP.md` for the stages. Do not skip stages:
each one must work on Sergio's real machine (`project/MACHINE.md`) before the next starts.

## Repository map

| Path | Owner | What |
| --- | --- | --- |
| `src/freefall/` | upstream + us | Python brain: models, speech, planner, safety gate |
| `clients/linux/`, `clients/core/` | upstream + us | Rust Linux client: capture, AT-SPI, input |
| `protocol/` | upstream | brain/client WebSocket protocol (change it first, then both sides) |
| `app/`, `clients/windows/` | upstream only | macOS and Windows clients: do not edit |
| `docs/` | upstream only | upstream's website: do not edit |
| `project/` | us | goal, roadmap, machine profile, decisions, workstreams |
| `scripts/agents/` | us | helpers for parallel agent work |

Keep our changes small and in their own modules where possible, so merging upstream stays easy.
New Linux-only features go in new files (for example `src/freefall/system/` for Bluetooth,
app launching and audio tools) rather than rewrites of upstream files.

## How agents work here

1. **One task, one branch, one worktree.** Never work on `main` directly.
   Run `scripts/agents/new-worktree.sh <agent> <short-topic>`: it creates
   `../cachivache-worktrees/<agent>-<topic>` on branch `agent/<agent>/<topic>` from the latest `main`.
   Agents never share a worktree, so parallel agents cannot clobber each other.
2. **Claim the work.** Pick an open item in `project/workstreams/` (or a GitHub issue labelled
   `agent-ready`), write your agent name and branch in it, and commit that first.
3. **Stay in scope.** Touch only the paths the workstream lists. If you need to change something
   outside it (the protocol, the safety gate), say so in the PR and keep that change separate.
4. **Test before you push.** `make test-brain` for Python, `make test-linux` for the Rust client,
   `make e2e-linux` when you change real Linux backends. Upstream's merge gate is `make ci`.
   Tests stay offline: fake providers, synthetic frames, no real input injection.
5. **Open a draft PR early**, fill in the template, and mark it ready when tests pass.
   Sergio merges. Agents never merge, force-push `main`, or rewrite someone else's branch.
6. **Record decisions.** A choice that another agent would otherwise re-litigate goes in
   `project/decisions/NNNN-title.md` (short ADR: context, decision, consequences).

## Commits and branches

- Branches: `agent/<agent>/<topic>` for agents, `feat/<topic>` or `fix/<topic>` for humans.
- Commits: Conventional Commits (`feat(linux): ...`, `fix(brain): ...`, `docs(project): ...`).
- One logical change per commit. Never commit secrets, `.env` files, model weights or recordings.

## Safety rules (non-negotiable, inherited from Freefall)

- Dry-run stays the default. Anything that acts goes through the safety gate and the kill switch
  (Esc twice / the stop shortcut).
- Sends, deletes, purchases, payments and credentials always ask Sergio first. The shopping agent
  never completes a checkout on its own.
- Password fields are never read. Camera frames and voice stay on the machine unless Sergio has
  picked a cloud model for that step, and the UI says so.
- No telemetry. Anything local listens on loopback only.

## Syncing with upstream

`upstream` is walidboulanouar/freefall. To pull their changes:

```bash
git fetch upstream && git switch -c chore/sync-upstream origin/main && git merge upstream/main
```

Resolve conflicts, run `make ci`, open a PR. Never rebase `main`.
Our workflows are Linux only (`project/decisions/0002-linux-only-ci.md`): when upstream changes
`.github/workflows/`, keep our versions and port only their Linux job changes.
