# North Star scoreboard

The wardrobe demo (ADR 0004 on ADR 0003) as steps in story order. **Each agent reads this
before every run, does its Next up, and updates its row (status, evidence) in the same PR that
lands the work.** No PRs only to update this file: the hourly director pass folds changes in.

**Progress:** 1 of 12 steps works on the laptop, 0 verified by Sergio (17 Dec 01:00 UTC).

## Next up

| Agent | Now | Done when | Queued behind it |
| --- | --- | --- | --- |
| Claude | 1. Press-once listening (#277) | Tap Super+T, then spoken requests act and rambling is ignored, on the ThinkPad build the app launches; end of speech to action median and p95 in the PR | No screen re-check after a confirmed system command (#284, 1.7 s median saved); weather without the router (#287); then steps 1-4 on the app's own launch path once merged |
| Codex | 12. Liquid Glass design (#261) | Logo, icons, tray, status window and all cards restyled, now-playing card included, merged and shown on the ThinkPad | 7. 3D avatar (#180) |

## Steps

Status ladder: `not started` → `built` → `passes CI` → `works on laptop` (real path, on the
build the desktop app launches, with evidence) → `verified by Sergio`.

All times are from the end of Sergio's speech (or his tap) to the visible result, median on the
ThinkPad. **Stretch** is the 100x-direction goal: when a step meets its target, its next PR aims
at the stretch.

| # | Step | Owner | Status | Measured now | Target | Stretch | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Press-once listening (tap Super+T, VAD, act per request) | Claude | built | 0.64-0.69 s end of speech to ✓ on instant paths (silent test, dry-run, #277 head, 450 ms hangover; was 0.9-1.1 s) | 1 s to action | 0.4 s | #277 |
| 2 | Music on, no Spotify window | Claude | passes CI | one-shot `--text` under systemd-run: 0.28 s warm, 0.73 s cold (+0.24 s speech to text); not yet through the installed app | 0.5 s | 0.15 s | #263, #194 |
| 3 | Volume down | Claude | works on laptop (exact phrases) | instant path 1 ms; natural phrasing now instant too (#279, silent test 0.99 s speech end to ✓) | 0.5 s | 0.15 s | #234, #237, #279 |
| 4 | Now-playing card | Claude and Codex | built | ThinkPad pending | 0.5 s | 0.2 s | #267, #261 |
| 5 | Hands-free three-pose capture | Claude (cards) | built (shutter logic) | – | 3 s for 3 shots, excluding the intentional 0.5 s hold and visible 3 s countdown per pose (kept: they are the user's safeguard) | 1.5 s | ADR 0004, #273, #281 |
| 6 | Unaltered studio cut-out | Claude (cards) | passes CI | – | 2 s | 0.5 s | #246, #249 |
| 7 | 3D avatar | Codex | built (spike) | [Three-view CPU check](../gpu-worker/README.md#extracting-outlines-on-the-cpu) 45.67 ms median, 77.45 ms p95 (synthetic 303 × 543). GPU build pending | 30 s | 8 s | #180, #195 |
| 8 | Shop search and product cards | Claude and Codex | built | ThinkPad pending | 3 s to first card | 1 s | #280, #285, #286, #261 |
| 9 | Image try-on | Codex | not started | – | 10 s per item | 3 s | ADR 0004 |
| 10 | Cloth physics drape | Codex | built (synthetic) | – | 20 s per garment | 5 s | #181, #227, #198, #257 |
| 11 | Catwalk finale | Codex | not started | – | 15 s to start | 5 s | ADR 0004 |
| 12 | Liquid Glass design | Codex | built (in progress) | Cloud Chromium product and music updates 33.3–33.4 ms median, 33.5–39.8 ms p95 (30 per theme). Cloud [WebKitGTK](../assets/linux/stage/README.md#live-stage-window) weather 64.8–68.2 ms median, 74.9–97.7 ms p95 (paired software runs). ThinkPad pending | 50 ms | 16 ms (one frame) | #261, #265, #271, [wardrobe previews](../assets/linux/stage/README.md#wardrobe-previews) |
| – | Web answer (weather-style) | Claude | works on laptop | 3.7 s median, 6.8 s p95 (silent tests: 4.9 s with route 2.0 s; then 2.8 s but titles only, answer call empty; #287 skips the route for listed cities and retries an empty answer) | 1.5 s | 0.6 s | #216, #253, #287 |

## Standing speed item (both agents, every night)

Alongside Next up: measure your slowest step on the real path, find its largest remaining cost,
remove it, and land a PR with before and after median and p95 (20+ runs, command included). Update
"Measured now" in the same PR. Tonight: Claude takes end of speech to first action and the web
answer (3.7 s); Codex takes card paint and the avatar pipeline's slowest stage.

## Waiting on Sergio

- Spotify Premium yes/no (only "play X" by name needs it; #186, #188).

## Director pass (Claude, hourly)

Rebuild the table from merged PRs, issues and test logs. Claude's Now: the earliest step not yet
`works on laptop` that Claude owns, is unblocked, does not compete for the laptop with Codex's Now,
and is not waiting on Sergio. Codex's Now follows Sergio's explicit order instead (AGENTS.md
"Current direction"): #261 design first, then #180 avatar, then #181/#227 physics, then the rest;
skip one only while it is blocked. A step counts toward Progress only when the evidence shows the
installed desktop app launching the tested build in its own context (not a one-shot run). Never mark `works on laptop`
without real-path evidence on the build the app launches; never mark `verified by Sergio`
without his own words.
