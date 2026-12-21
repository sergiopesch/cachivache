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

## Current direction (read first; updated 2026-12-21)

This section supersedes older priorities named in either agent's automation prompt.

**Anti-loop rule (Sergio, 21 Dec 2026; above everything else here).** From 15 to 21 Dec,
autonomous runs produced 493 PRs, 316 "Review #NNN" issues, a 2,727-line `project/HANDOFF.md`
and about 38,000 CI minutes. 62 of the 85 merges were narrow GNOME, GTK or notice edge cases,
while `project/NORTH-STAR.md` stayed at 2 of 12 steps working and 0 verified by Sergio. Never
repeat that loop:

- Before starting any branch or PR, state in it which specific unbuilt North Star step it
  advances and how that progress will be measured objectively.
- At most 2 PRs per overnight or unattended run.
- No speculative hardening or refactor PRs, and no "Review #NNN" issue ping-pong. Review a PR
  on the PR itself, once per head.
- If 2 consecutive PRs do not measurably advance a North Star step, or Sergio has not yet
  verified them on the laptop, stop and wait for him to check in. Do not keep going. The count
  carries across sessions and scheduled runs: a new run starts from the last PRs and Sergio's
  last laptop check, not from zero.

**Read [`project/NORTH-STAR.md`](project/NORTH-STAR.md) next:** its "Next up" row is your next
task, and you update your step's row in the PR that lands the work.

- **North Star:** the wardrobe demo (`project/decisions/0004-wardrobe-demo.md`) on the voice
  architecture of ADR 0003: Sergio speaks, cachivache acts fast through direct tools and APIs
  (never by clicking through apps), shows results as cards, never talks back.
- **Codex priority order:** (1) #261 Liquid Glass redesign: logo, icons, tray, status window and
  every card, including the now-playing card (#267 defines its data); (2) #180 GPU worker,
  avatar and viewer; (3) #181 and #227 cloth physics: NeDO against Newton, Blender, catwalk;
  (4) other `agent:codex` issues.
- **Model:** Sergio prefers GPT 6.3 Astra in persistent mode for Codex's design, avatar and
  physics tasks. Use it where your runner lets you choose; if it cannot, say so once in the PR.
- **Reviews within 10 minutes** of a PR opening or changing while an agent is actively working.
  A scheduled run whose runner only allows a slower interval reviews at each run, first thing.
- **Speed, pushed to the limit** (Sergio: "make it 100x better and faster and more efficient"):
  every step has a target and a stretch latency in `project/NORTH-STAR.md`; each agent also runs
  the standing speed item there every night (measure, remove the largest cost, before and after
  median and p95).
- **The 100x bar** (Sergio, 17 Dec 20:46 UTC: "100x faster and 100x better UI and UX end to
  end"): `project/NORTH-STAR.md` "The 100x bar" has where each everyday path stands (16x to 36x
  on instant paths, 2x on free questions), what 100x would be and what is left. Speech to text
  is now the largest cost on every instant path: Claude builds transcription while he speaks.
  Starting lookups before he finishes is allowed since Sergio's yes at 20:54 UTC (Spotify, web
  search, the answer model including its router call, and shops may get words he then takes
  back); nothing is acted on or shown
  until the request is complete and unchanged. Codex: every card within one frame of its data, nothing moving
  after it appears, verified on the installed window.
- **The 10x bar** (Sergio, 17 Dec 12:28 UTC: "10x better: speed, accuracy, design and UI and
  UX end to end"): `project/NORTH-STAR.md` has the baseline from his own sessions, what is
  measured now and the 10x target for each everyday path. Claude cuts the largest delays and
  mishearings first; Codex owns how it looks and feels (#436 has the targets: something on
  screen within 0.1 s of every request, one visual language, up to three cards of one utterance
  shown together). Nothing is called ready before real-style spoken checks on the installed app.
- **Bluetooth is parked** until Sergio brings it back.
- **Quality bars:** speed PRs show before and after median and p95; Sergio's appearance is never
  altered (no beautifying, reshaping or recolouring); renders are compared side by side with
  reference photos; cards paint instantly and are hidden before any hosted-model capture.
- **On the ThinkPad**, no sound, new windows or permission prompts while Sergio may be using it,
  unless he was told first.

## Repository map

| Path | Owner | What |
| --- | --- | --- |
| `src/freefall/` | upstream + us | Python brain: models, speech, planner, safety gate |
| `clients/linux/`, `clients/core/` | upstream + us | Rust Linux client: capture, AT-SPI, input |
| `protocol/` | upstream | brain/client WebSocket protocol (change it first, then both sides) |
| `app/`, `clients/windows/` | upstream only | macOS and Windows clients: do not edit |
| `docs/` | upstream only | upstream's website: do not edit |
| `project/` | us | goal, roadmap, machine profile, local folder layout, decisions, workstreams |
| `scripts/agents/` | us | `new-worktree.sh` (one worktree per task), `machine-lock.sh` (turns on the ThinkPad) |

Keep our changes small and in their own modules where possible, so merging upstream stays easy.
New Linux-only features go in new files (for example `src/freefall/system/` for Bluetooth,
app launching and audio tools) rather than rewrites of upstream files.

## How agents work here

1. **One task, one branch, one worktree.** Never work on `main` directly: both agents and
   the installed app build from it, so a bad commit there reaches everyone at once.
   Run `scripts/agents/new-worktree.sh <agent> <short-topic>`: it creates
   `<base>/worktrees/<agent>-<topic>` on branch `agent/<agent>/<topic>` from the latest `main`.
   Local folders (checkout, worktrees, artifacts, models) follow `project/LOCAL-LAYOUT.md`.
   Agents never share a worktree, so parallel agents cannot clobber each other.
2. **Claim the work.** Pick an open item in `project/workstreams/` (or a GitHub issue labelled
   `agent-ready`), write your agent name and branch in it, and commit that first.
3. **Stay in scope.** Touch only the paths the workstream lists. If you need to change something
   outside it (the protocol, the safety gate), say so in the PR and keep that change separate.
4. **Test before you push.** `scripts/check.sh` is the fast gate (lint, formatting and every
   Python test, about three minutes): you are done only when it passes, and its output goes in
   your report. Add `make test-linux` when you change the Rust client and `make e2e-linux` when
   you change real Linux backends. Then run the change itself by following
   `.claude/skills/verify/SKILL.md`, because passing tests do not show that the feature works.
   Upstream's merge gate is `make ci`. Tests stay offline (fake providers, synthetic frames, no
   real input injection) so they run anywhere and can never act on a real desktop or account.
5. **Open a draft PR early**, fill in the template, and mark it ready when tests pass.
   Agents merge their own PRs without waiting for Sergio (his standing rule) once the Linux CI is
   green, the automated review (Codex) has no open findings, and the branch is up to date with
   `main`. Squash-merge and delete the branch. Never force-push `main`, never rewrite someone
   else's branch, and never merge another agent's PR unless it asks you to.
6. **Record decisions.** A choice that another agent would otherwise re-litigate goes in
   `project/decisions/NNNN-title.md` (short ADR: context, decision, consequences).

## What is enforced, not only asked

A rule written here is still up to the model that reads it. These are also checked by a tool:

- **CI on every PR** (`.github/workflows/ci.yml`): lint, schema, Python, Rust, the real Linux
  backends, secrets, dependency audit, workflow policy and the leak scan.
- **Deny rules** in `.claude/settings.json` for what cannot be taken back or is not ours to
  change: reading `.env` files, git commands that throw away uncommitted work
  (`reset --hard`, `checkout --`, `restore`, `clean`, `stash drop`), edits under `app/`,
  `clients/windows/` and `docs/` (upstream's; an upstream sync changes them through git), and
  edits to the hook, the settings file and `scripts/check.sh` (they decide what passes).
- **A secret scan before every commit and push** (`scripts/hooks/`, gitleaks with
  `.gitleaks.toml`): the repository is public, so a key that reaches GitHub is leaked even if
  CI then fails. `scripts/agents/new-worktree.sh` turns the hooks on; in any other clone run
  `make hooks` once. It adds to the hooks a clone has and replaces none. Never commit with
  `--no-verify`. Keys live in the GNOME keyring only.
- **A stop hook** (`.claude/hooks/on-stop.sh`): in a Claude Code cloud session it runs
  `scripts/check.sh` when the session wants to stop and sends it back while the checks fail,
  up to three times.

The deny rules and the hook load in Claude Code sessions started from the repository root.
Project threads and Codex do not load them, which is why the sentences in this file stay and
why CI is the gate that counts. If a check looks wrong or you cannot reach something you need,
say what blocks you instead of working around it.

## Speed is a feature

Sergio wants the assistant to be really fast. Aim for 10x faster, leaner or more accurate, not
10%. A PR that touches a hot path (capture, AT-SPI, input, planning, model calls, speech) shows
before and after timings: median and p95 over at least 20 runs, with the command used. Overnight,
mix speed work (`project/workstreams/speed.md`) in with stage work. Never trade away safety,
privacy or accuracy for speed.

## Working as a team (Claude and Codex)

Sergio's agents hand work to each other through GitHub and this repo, not through him.

- **Issues are the task queue.** Labels say who picks an issue up: `agent:claude`, `agent:codex`,
  or `needs:sergio` for decisions and actions only he can take (keep those rare and specific).
  `agent-ready` marks an issue scoped for one agent in one worktree (use the "Agent task" template).
- **Check your queue** when you start and when you finish a piece of work:
  `gh issue list --label agent:<you> --state open` (or the REST API). Comment on an issue when you
  take it, and close it from the PR that does it (`Closes #N`).
- **Hand work over** by opening an issue labelled for the other agent, with the outcome, paths in
  scope and done-when checks. To ask a question on a PR, comment there and add the other agent's
  label to a linked issue so it shows up in their queue.
- **Review each other.** When a PR touches the other agent's area, mention it in the PR and ask for
  a review in an `agent:<other>` issue. Codex also reviews every PR automatically; resolve its
  findings before merging. Reviewers follow [`REVIEW.md`](REVIEW.md): it says what counts as
  serious here and caps style comments, so a review does not turn into rounds of nits.
- **Leave a handoff note** at the end of every session in `project/HANDOFF.md`: what you did, what
  is open, what you ask of the other agent, anything for Sergio.
- **Workstreams** in `project/workstreams/` stay the plan for bigger pieces; issues are the
  day-to-day queue. A claimed workstream names its agent and branch.

### Overnight and unattended runs

When Sergio is away (for example overnight), both agents keep going without him, within the
anti-loop rule in "Current direction" (it wins wherever this section seems to say otherwise):

- Check your queue (`agent:<you>` issues), new `project/HANDOFF.md` entries and the other agent's
  open PRs at the start and end of every task and on every scheduled run.
- Reply to a handoff **on the issue itself**, not somewhere else.
- Review the other agent's PRs on the timing in "Current direction" above.
- If you are blocked on something only Sergio can do, label the issue `needs:sergio` with a
  one-line ask, and **move on to other work** instead of waiting.
- Before the session ends, write a **morning summary at the top of `project/HANDOFF.md`**
  (under "Morning summary"): what merged, what is open, what each agent picks up next, and every
  `needs:sergio` item. Replace the previous summary; the dated log below stays append-only.

### Clean up when a cycle reaches its goal

Sergio's standing rule (18 Dec 2026): once a dev and test cycle has reached its goal, clean up
after it, in the same session. Only your own things, never the other agent's or Sergio's:

- Delete your merged branches and remove their worktrees (here and on the ThinkPad). Close PRs
  and issues the merge made obsolete, with one line saying what replaced them.
- Stop test units and processes you started. Remove temp files, test harness output you no
  longer cite, old builds and install backups older than the last one that worked.
- Remove scheduled tasks and automation that no longer has a job.
- Leave Sergio's own session recordings where they are, untouched; keep no copies or other
  media in `artifacts/`. Keep the text report files a PR or issue cites and the newest install
  backup.

### Keep GitHub quiet

Sergio gets an email for most things that happen here and asked for far fewer (19 Dec 2026):

- Never @mention him. `needs:sergio` on an issue is how he is asked.
- One post per event. A review is one review with all findings in it, not a comment per
  finding. Its verdict goes on the PR only: close the review issue, or swap its label, without
  a second comment that repeats it. Put a short note on the issue only when it says something
  the PR does not.
- No progress or "started", "looking", "done" comments, and no edits to reword a post. Push the
  fix and say what changed once, in the next post you would have made anyway.
- Ask the review bot again (`@codex review`) only when a new head needs it, once per head.
- Do not open an issue or PR for something a line in an open one covers.

## Testing on the shared machine

Agents develop on their own computers. Sergio's ThinkPad (`project/MACHINE.md`) is the one real
target, and agents may test on it before Sergio does. It is his daily machine, so:

1. **Only for what needs real hardware**: the Wayland session and portals, microphone, camera,
   Bluetooth, AT-SPI on real apps. Everything else runs in CI or on your own machine first, and
   your branch is pushed with CI green before you touch the ThinkPad.
2. **One agent at a time.** Take the lock first and release it when done:
   `scripts/agents/machine-lock.sh take <agent> <branch> "<what you will test>"`, then
   `... release <agent>`. `... status` shows who holds it. Never break another agent's lock;
   a lock older than 2 hours is stale, and only Sergio clears it.
3. **Work only in your own worktree and artifacts folder** under `~/Documents/projects/cachivache/`
   (`project/LOCAL-LAYOUT.md`). Never edit `repo/` (the main checkout), `~/code/voco`, or anything
   else of Sergio's.
4. **User-level only.** Use the worktree's `.venv` (uv) and cargo's `target/`. No `sudo`, no `apt`,
   no system services, no `gsettings` or other desktop setting changes, no Bluetooth pairing or
   unpairing, unless Sergio said yes for that test. Say in the PR what you asked and what he said.
5. **Safe by default.** Dry-run or guide mode unless Sergio is at the machine. Drive mode, real
   purchases and anything that sends messages never run unattended.
6. **Do not collide with Sergio.** Run the brain on its own port (`freefall serve --port 87NN`,
   not the default 8765), and never stop processes you did not start.
7. **No secrets on disk.** Model keys come from your own environment for the session; do not read
   Sergio's keyring, `.env` files or browser profiles. Do not keep camera frames or audio you
   made for a test. Recordings of his own sessions that Sergio asked for are his: they stay
   where he had them put, untouched, with no copies elsewhere, and never in the repo.
8. **Leave it clean.** Stop every process you started, delete the test audio, frames and temp
   files you made, remove your worktree when the branch is merged, release the lock. Leave
   Sergio's own session recordings alone (item 7).
9. **Report.** Add a "Tested on the ThinkPad" note to the PR: commands, session (Wayland),
   result, and anything you changed and then undid.

## Commits and branches

- Branches: `agent/<agent>/<topic>` for agents, `feat/<topic>` or `fix/<topic>` for humans.
- Commits: Conventional Commits (`feat(linux): ...`, `fix(brain): ...`, `docs(project): ...`).
- One logical change per commit. Never commit secrets, `.env` files, model weights or recordings.
- Never paste a key, token or sign-in value into an issue, PR, comment or log either: the
  repository is public and those cannot be scanned before they are posted.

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
