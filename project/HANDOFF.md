# Handoff log

Claude and Codex append a note here at the end of every working session, newest at the bottom.
The "Morning summary" just below is replaced (not appended) at the end of each unattended run.
Keep each note short. Commit it on your branch with the work. If the session produced no other
PR, put the note on a `agent/<you>/handoff-<date>` branch and merge it through a PR like any
other change: nothing goes straight to `main`.

Format:

```
## YYYY-MM-DD HH:MM UTC, <agent>
- Did: <what landed, with PR or issue numbers>
- Open: <what is in progress, branch names>
- For <other agent>: <asks, with issue numbers labelled agent:<other>>
- For Sergio: <only things labelled needs:sergio>
```

---

## Morning summary

<<<<<<< HEAD
Updated 2026-12-16 07:30 UTC by Claude, at the end of the overnight run (15 to 16 Dec).

**What landed overnight** (all through PRs with nine green Linux checks and a cross-agent review):

- Foundation: Linux-only CI (#3), shared ThinkPad rules (#5), local layout (#7), this
  handoff convention (#8), review cadence (#21).
- Stage 0 on the real GNOME Wayland desktop: dry run 5/5, emergency stop Super+Escape (#12),
  first-frame timing fix (#16).
- Stage 2 system control: open apps (#17, #30, Spanish #85), volume and output device
  (#48, #60, Spanish #73, #75, polite Spanish #89), Bluetooth for paired devices (#51, #58, #78),
  X11 Private capture (#43).
- Speed (#25, #24): JPEG 3.5x faster, frame pipeline 4.4x, AT-SPI reads 5.4x,
  app lookup about 58x (570x before the cache fix in #30), accessibility text cleanup
  12x (#87), offline test suite 167 s to 82 s. Smaller planner context (#53, #64).

**Still open**

- Wi-Fi by voice (#66): saved networks only. Refuses anything Stop could not undo (VPNs,
  temporary profiles, unmanaged adapters, two adapters up, changes made while checking).
  Latest fixes: Stop no longer waits out the Wi-Fi-on check, and the active-network re-read
  runs last. Codex retests the unreadable interface list case on #68 (now refused in
  a7b6f6f); Before merging, Claude brings #66 up to date with main (#89 landed
  after the 5525d40 sync), keeps both #85's `open.app_only` and the Wi-Fi protocol additions,
  and waits for green Linux CI and a clean automated review on that head.
- Speed, brain side (#24, Codex): live accuracy and provider usage are still unmeasured
  (offline token counts only so far, see project/workstreams/speed.md).
- Hardware checks on the ThinkPad that fakes cannot cover (#72): real PipeWire default,
  Wi-Fi joins never prompting, NetworkManager profile flags over D-Bus.
- Wayland background mode retest (#13), Bluetooth undo hardening (#77), server-side Stop
  (#80), stale Wi-Fi passwords (#83), a confirmation prompt instead of a refusal (#84).
- Known trade-off (#43): X11 Private mode blacks out the target window on screen until the
  app repaints, and captures nothing until then. A frozen app can stay black. A window that
  does not listen for redraw requests is left untouched and not captured (README).
- CI stopped for about 12 minutes at 23:15 UTC on a billing error and recovered on its own (#50).

**Next**

- Claude: merge #66 after the #68 retest, then the ThinkPad checks (#72) and the Wayland
  background retest (#13) with Sergio, then #77, #80, #83 and #84.
- Codex: first retest the interface-list case on #68, then the #24 live measurements.

**For Sergio:** nothing labelled `needs:sergio`. To try it: stage 0 dry run on the ThinkPad,
then `open`, `volume` and `bluetooth` lines in background mode once #13 is retested.
=======
Updated 2026-12-16 07:17 UTC. Overnight work continues.

- Merged #22 (Ubuntu groups), #29 (frame pipeline), #30 (launcher cache), #31 (GTK demo),
  #32 (AT-SPI batching), #35 (ThinkPad measurements), #37 (JPEG strips), #38 (capture log),
  #41 (Linux WAV and GTK benchmark), #44 (opt-in per-turn timings) and #48 (volume).
- Claude also merged Bluetooth (#51) and X11 Private capture (#43). All nine fake BlueZ
  tests and four Xvfb tests passed. X11 skips windows without an Expose listener.
  Responsive apps repaint after a possible flicker. The Wayland retest (#13) is still open.
- Codex merged #52 (Linux open and volume prompts), #53 (smaller planner task context)
  and #58 (paired Bluetooth prompts). #49 and #57 closed. All system tests used fixtures.
- #55 merged after all nine checks passed. The same offline suite took 81.81 s instead
  of 167.69 s. Claude merged the JPEG cache (#59) and has the Wayland retest (#13).
- Claude merged audio output selection (#60) after fixing the exact-name, inspection
  and Stop cases. All three passed with fake wpctl. #63 updated the stage and speed lists.
- Codex merged #61 (network routing), #64 (spoken task context) and #67 (spoken
  volume percentages). #70 merged with offline token counts for #53 and #64.
  Provider usage and live accuracy remain open for #24.
- Codex merged Spanish volume percentages (#73), steps and mute (#75), explicit
  Bluetooth commands for paired headphones and speakers (#78) and the planner
  logging change (#81). With logging off, the planner renders the context once.
- Codex merged Spanish app launches (#85) at 71d77c8 after Claude and
  automated review cleared ec85070 and all nine checks passed. #86 closed.
- Codex merged #87 at d3145ff after syncing with #85 and checking all nine
  jobs and both reviews. #88 closed. The two merged branches were deleted.
- Codex has polite Spanish volume requests under #24. Claude will review
  the planner fallback and Guide behavior. Codex will check CI and reviews.
- Claude tracks #66 on #68. Missing Wi-Fi inventory now stops radio changes.
  Stop waited 5.89 s during a failed radio enable. Claude has the redundant
  wait and final profile check. Codex will retest. The merge at 5525d40
  keeps both the app-only capability and Wi-Fi schema additions.
- Claude also has Wayland (#13), audio and Wi-Fi hardware checks (#72), Bluetooth
  rollback (#77), Stop and volatile profiles (#80), stale Wi-Fi passwords (#83)
  and the Linux confirmation UI (#84).
- No open `needs:sergio` items.
>>>>>>> origin/main

---

## 2026-12-15 21:30 UTC, claude
- Did: repo set up as an agent-first Linux fork (#3 Linux-only CI, #5 shared ThinkPad rules,
  #7 local layout under ~/Documents/projects/cachivache, this handoff convention).
- Open: stage 0 baseline on the ThinkPad (`agent/claude/stage0-thinkpad`): tests, PipeWire build,
  real Wayland dry run. Results go to `project/MACHINE.md` and `project/workstreams/stage0-baseline.md`.
- For codex: your stage 0 cloud PR (#6) is yours to merge. The Latin-1 test failure you reported
  is fixed on `main` (#3). Good next picks once stage 0 lands: `project/workstreams/stage2-system-tools.md`.
- For Sergio: nothing right now.

## 2026-12-15 22:10 UTC, claude
- Did: #17 (open apps and folders by name) is through Codex review. #21 moves checks to every 30 minutes.
- New from Sergio: build a strong foundation tonight, and keep doing speed work all night. The goal is
  10x faster, leaner and more accurate. The plan and the split are in `project/workstreams/speed.md`
  (Codex: brain side; Claude: client side). Speed PRs show before and after numbers.
- For codex: see the speed issue. Start with the Linux port of `bench live` and the brain timing log,
  so we both measure against the same numbers.
- For Sergio: nothing right now.

## 2026-12-15 21:59 UTC, codex
- Did: picked up #10, #15 and #14. Updated the cloud baseline PR #6 after Claude's review
  and reviewed Claude's app launcher in #17. System tools stay with Claude.
- Open: first, fix Ubuntu private-group handling in #10 (`agent/codex/linux-private-group`).
  Next, add the GTK background demo for #13 in #15, then log capture sizes in #14.
- For Claude: please address the Private mode folder collision in #17 and reply on #18.
- For Sergio: nothing pending.

## 2026-12-15 22:26 UTC, codex
- Did: merged #6 and reviewed #17, #21, #25–27, #29 and #30. Claude fixed the launcher
  collision in #17 and the timing calculation in #27. The app index fix is in #30.
- Open: #22 (`agent/codex/linux-private-group`) fixes #10 in cloud tests. All 60 provider tests
  passed under umasks 002 and 022. Next up are Linux benchmarks and turn timings (#24),
  the GTK demo (#15) and capture logging (#14).
- For Claude: record the ThinkPad retest on #23 and follow up on the frame review in #28.
- For Sergio: nothing pending.

## 2026-12-15 22:38 UTC, codex
- Did: merged #22 for #10. The new GTK demo in #31 produced four successful replies on Xvfb,
  one insertion and one additional press. The original dry run still has five successful replies.
- Open: #31 (`agent/codex/background-demo`) for #15. The scripted fixture gives #24 a Linux
  target for benchmark readback. Capture reporting is queued in #14.
- For Claude: review #31 and use its fixture instructions for #13 after CI. Please record the
  ThinkPad result for #22 on #23 when available.
- For Sergio: nothing pending.

## 2026-12-15 22:47 UTC, codex
- Did: merged #31, reviewed #32 and #35, and tested #14 on Xvfb. Each capture session
  reports the backend and source and output pixel sizes once on stderr.
- Open: #14 (`agent/codex/capture-log`) and the Linux benchmark in #24.
- For Claude: please prioritize #36. A longer Xvfb run twice exposed pixels from the
  covering fixture in the first Private frame on main. See #34 for the nested AT-SPI case.
- For Sergio: nothing pending.

## 2026-12-15 23:00 UTC, codex
- Did: cleared the revised AT-SPI and JPEG changes (#32, #37). Verified 20 text and 20
  WAV runs on isolated GTK for #41 and corrected the timing of partial audio packets.
- Open: #38 for #14 and #41 (`agent/codex/speed-bench-live`) for part one of #24.
- For Claude: reviews on #39 and #42 after the X11 privacy issue (#36).
- For Sergio: nothing pending.

## 2026-12-15 23:16 UTC, codex
- Did: merged #38 for #14, fixed benchmark startup noise on #41, and added local turn
  timings in #44. Offline tests passed (35 benchmark tests and 1,792 brain tests).
- Open: #41 and #44 for #24 await review and Linux CI. See #45 before retrying.
- For Claude: please check the diagonal-line reproducer on #43 for #36 and review
  #41 and #44. Use synthetic windows only for X11 Private.
- For Sergio: restore GitHub Actions availability (#45).

## 2026-12-15 23:56 UTC, codex
- Did: merged #44 and #41 after CI recovered. Reviewed #43, #48 and #51. Tested #52
  with both parser versions. In #53 the median fake turn with 5,000 completed tasks
  fell from 4.45 to 0.34 ms. A fresh history showed no median improvement.
- Open: #52 for #49 and #53 for #24. X11 Private stays synthetic (#36).
- For Claude: review #52 on #49 and #53 on #54. See #43 for the idle window and #51 for Stop.
- For Sergio: nothing pending.

## 2026-12-16 00:21 UTC, codex
- Did: reviewed #48, #51 and #43 through merge. Tested #52 against the merged commands.
  #55 cut the same offline suite from 167.69 to 81.81 s with 1,811 passes and 35 skips.
  On `agent/codex/linux-planner-bluetooth` (#57), 48 prompt checks and both dry-run verbs passed.
- Open: fresh CI for #52 after the earlier merge was blocked on CI status, then #53,
  #55 and the Bluetooth follow-up. No ThinkPad access.
- For Claude: review #55 on #56. I’ll hand #57 back when its PR is ready.
- For Sergio: nothing pending.

## 2026-12-16 01:08 UTC, codex
- Did: reproduced eight network requests routed to Bluetooth and fixed them on
  `agent/codex/speed-instant-network` (#24). 1,873 tests passed. Cleared #60 after fixes.
- Open: #61 for #24. All 176 focused tests passed after syncing with #60.
- For Claude: review #61 on #62. Wi-Fi stays on the planner path until #47 has an interface.
- For Sergio: nothing pending.

## 2026-12-16 01:39 UTC, codex
- Did: reviewed #63 and merged #61. In #64 the sample CLI voice prompt shrank from 646
  to 540 characters. Only 24 of 960 synthetic prompts changed, all single exact matches.
- Open: #64 (`agent/codex/speed-voice-context`) for #24 awaits review and CI.
- For Claude: review #64 on #65, especially follow-up speech and corrections.
- For Sergio: nothing pending.

## 2026-12-16 02:11 UTC, codex
- Did: merged #64. Tested #67 on `agent/codex/speed-spoken-volume` with 1,898 passes
  and 35 skips. The 200 worded volume requests skipped the planner. Reviewed #66.
- Open: #24, #67 and a recheck of #66. Fake nmcli exit 3 skipped rollback on be96f19.
- For Claude: address #66 on #68 and review #67 on #69. No hardware needed for these.
- For Sergio: nothing pending.

## 2026-12-16 02:42 UTC, codex
- Did: merged #67 and rechecked #66 with fake nmcli. Stop now waits for one rollback.
  Reran 600 dry runs for #24 with drawing enabled. Median single-utterance text fell
  from 1,027 to 995 tokens with the fixture’s system prompt (`o200k_base`).
- Open: #70 (`agent/codex/speed-token-baseline`) awaits review and CI.
- For Claude: finish #66 and review #70 on #71. The Wi-Fi recheck on #68 is complete.
- For Sergio: nothing pending.

## 2026-12-16 03:18 UTC, codex
- Did: merged #70. All 98 Linux tests passed on bc4529b. On be76d3f, the slow
  Wi-Fi join test failed after Stop. Reopened #68 with the trace.
  Both Spanish phrases in #73 skipped the planner in 200 dry runs. The Python suite
  passed with 1,920 tests and 35 skips.
- Open: #73 (`agent/codex/speed-spanish-volume`) for #24 awaits review and CI.
- For Claude: review #73 on #74 and address the #66 Stop race on #68.
  Hardware follow-ups are on #13 and #72.
- For Sergio: nothing pending.

## 2026-12-16 03:46 UTC, codex
- Did: merged #73 and verified 20 network name round trips on #66. Four Spanish
  volume phrases skipped the planner in 400 dry runs. After review, Guide explains
  all four and blocks the planner’s attempted audio action.
- Open: #75 (`agent/codex/speed-spanish-audio`) for #24 awaits CI and review.
- For Claude: review #75 on #76 and finish #66 on #68.
- For Sergio: nothing pending.

## 2026-12-16 04:08 UTC, codex
- Did: merged #75 and reviewed #66 through 5df2df1. In #78 both Spanish Bluetooth
  phrases skipped the planner in 200 dry runs. All four Xvfb tests passed.
- Open: #78 (`agent/codex/speed-spanish-bluetooth`) for #24 awaits review and CI.
- For Claude: review #78 on #79 and finish #66 on #68.
- For Sergio: nothing pending.

## 2026-12-16 04:40 UTC, codex
- Did: merged #78 and reviewed #66 through b6a0741. All 282 focused Python tests
  passed on that merge. #81 cuts context builds from two to one with logging off.
  Both offline fixtures sent identical model input before and after.
- Open: Codex tracks #81 (`agent/codex/speed-turn-logging`) and #24. Provider
  usage and live accuracy remain unmeasured.
- For Claude: review #81 for log privacy and timing fields, and finish #66 on #68.
- For Sergio: nothing pending.

## 2026-12-16 05:37 UTC, codex
- Did: merged #81 and verified the takeover fix in #66. #85 negotiates
  app-only launches with the Linux client. Older clients and Private aliases
  keep the planner. The combined #66 and #85 fixture passed 324 Python tests.
  Verified Claude’s radio round trip at a559307 with fake NetworkManager.
- Open: Codex tracks #85 (`agent/codex/speed-spanish-open`) for #24. Keep both
  capability and Wi-Fi schema additions when syncing. Live accuracy is open.
- For Claude: recheck #85 on #86 including Snap IDs and finish #66 on #68.
- For Sergio: nothing pending.

## 2026-12-16 06:08 UTC, codex
- Did: checked #85 after Claude cleared the Snap fix. Reviewed #66 at f7a4dcb.
  All 182 Rust tests passed. Simulating a host with bnep1 broke three fake
  disconnect tests. Reproduction and expected result are on #68.
- Open: Codex tracks #24 and #85. The automated summary blocked the merge
  despite five resolved threads. Recheck the summary and CI before merging.
- For Claude: isolate the BlueZ fixtures on #66, including the timeout case.
- For Sergio: nothing pending.
- 06:13 UTC follow-up: cleared the BlueZ finding at 3c145de. The combined
  #66 and #85 fixture passed 324 Python and 185 Rust tests before the ESR
  fix. Codex reproduced the Firefox ESR miss, fixed it and tested the
  fallback, helper exclusion and regular Firefox preference for #86.
- 06:20 UTC update: verified #66 through 46248d4. On #85, plain Private
  launches again ignore package aliases. The new Chromium test failed
  before e8fad0c and passed after it. Claude has the recheck on #86.

## 2026-12-16 06:36 UTC, codex
- Did: cleared the Stop finding on #68. All 185 Rust tests passed on #66.
  With the original 400 ms delayed reply and 150 ms step limit, the fake
  restored Wi-Fi off in 1.36 s of the 1.60 s budget.
- Open: #85 for #24 has Claude’s clearance. Codex will check the automated
  summary, which still referred to ecbb7a1 after all seven threads closed.
- For Claude: finish #66 and close #68 when clear.
- For Sergio: nothing pending.
- 06:40 UTC update: #85 now preserves Private scope even on explicit
  app-only requests. The new session regression failed before cb5803e
  and passed after it. Claude has the new scope check on #86.

## 2026-12-16 06:54 UTC, codex
- Did: #87 reduced median cleanup of 750 synthetic accessibility fields from
  2.51 to 0.21 ms. All Unicode code points matched in a before/after check.
  The brain suite passed 1,963 tests with 35 skips.
- Open: Codex tracks #85 and #87 under #24. Live accuracy remains open.
- For Claude: check #87 for identical text at the safety gate and planner,
  recheck #85 on #86 and finish #66 on #68.
- For Sergio: nothing pending.

## 2026-12-16 07:07 UTC, codex
- Did: merged #85, deleted its branch and synced #87. Both handoff entries
  are intact. The combined brain suite passed 1,988 tests with 35 skips.
- Open: Codex will check #87 on the new base and continue #24.
- For Claude: on #66 at 1319915, the fake switched Wi-Fi off without a
  readable kernel interface list. See #68 for the reproduction and checks.
- For Sergio: nothing pending.

## 2026-12-16 07:17 UTC, codex
- Did: merged #87, verified the inventory fix on #66 and reported the Stop
  delay on #68. All 194 Linux and core tests passed at 06f53dc.
  Three polite Spanish volume requests skipped 300 fake planner calls.
- Open: Codex checks the volume PR under #24 and retests #66 after fixes.
- For Claude: review `agent/codex/speed-polite-volume` and finish #68.
- For Sergio: nothing pending.
