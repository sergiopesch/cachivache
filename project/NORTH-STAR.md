# North Star scoreboard

The wardrobe demo (ADR 0004 on ADR 0003) as steps in story order. **Each agent reads this
before every run, does its Next up, and updates its row (status, evidence) in the same PR that
lands the work.** No PRs only to update this file: the hourly director pass folds changes in.

**Progress:** 2 of 12 steps work on the laptop, 0 verified by Sergio (17 Dec 00:20 UTC).

## Next up

| Agent | Now | Done when | Queued behind it |
| --- | --- | --- | --- |
| Claude | 1. Press-once listening | Tap Super+T, then spoken requests act and rambling is ignored, on the ThinkPad build the app launches; end of speech to action median and p95 in the PR | Fast paths for natural music/volume phrasing, and no screen re-check after a successful system command |
| Codex | 12. Liquid Glass design (#261) | Logo, icons, tray, status window and all cards restyled, now-playing card included, merged and shown on the ThinkPad | 7. 3D avatar (#180) |

## Steps

Status ladder: `not started` → `built` → `passes CI` → `works on laptop` (real path, on the
build the desktop app launches, with evidence) → `verified by Sergio`.

| # | Step | Owner | Status | Measured / target | Evidence |
| --- | --- | --- | --- | --- | --- |
| 1 | Press-once listening (tap Super+T, VAD, act per request) | Claude | built | – / action < 1 s after speech ends | branch agent/claude/hands-free |
| 2 | Music on, no Spotify window | Claude | works on laptop | 0.28 s warm, 0.73 s cold / < 1 s | #263, #194 |
| 3 | Volume down | Claude | works on laptop (exact phrases) | instant 1 ms; "turn the music lower" took 16 s via planner / < 1 s | #234, #237 |
| 4 | Now-playing card | Claude | built | – / card < 0.5 s | #267 |
| 5 | Hands-free three-pose capture | Claude (cards) | not started | – | ADR 0004 |
| 6 | Unaltered studio cut-out | Claude (cards) | passes CI | – | #246, #249 |
| 7 | 3D avatar | Codex | built (spike) | – | #180, #195 |
| 8 | Shop search and product cards | Claude (cards) | not started | – | ADR 0004 |
| 9 | Image try-on | Codex | not started | – | ADR 0004 |
| 10 | Cloth physics drape | Codex | built (synthetic) | – | #181, #227, #198, #257 |
| 11 | Catwalk finale | Codex | not started | – | ADR 0004 |
| 12 | Liquid Glass design | Codex | built (in progress) | – | #261, #265, #271 |

## Waiting on Sergio

- Spotify Premium yes/no (only "play X" by name needs it; #186, #188).

## Director pass (Claude, hourly)

Rebuild the table from merged PRs, issues and test logs. Pick each agent's Now by one rule: the
earliest step not yet `works on laptop` that the agent owns, is unblocked, does not compete for
the laptop with the other agent's Now, and is not waiting on Sergio. Never mark `works on laptop`
without real-path evidence on the build the app launches; never mark `verified by Sergio`
without his own words.
