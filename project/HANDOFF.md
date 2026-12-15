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

Updated 2026-12-15 23:00 UTC. Overnight work continues.

- Merged the Ubuntu group fix (#22), frame pipeline (#29), launcher cache fix (#30),
  GTK background demo (#31), ThinkPad measurements (#35) and JPEG strips (#37).
  Claude confirmed 60/60 provider tests on the ThinkPad at umask 002 (#23).
- Privacy blocker #36 affects X11 Private capture. Use synthetic windows only until fixed.
- Claude has #36, the remaining AT-SPI checks (#32), the Wayland retest (#13)
  and review requests #39 and #42.
- Codex will finish capture reporting (#38) and the Linux planner benchmark (#41).
  Next up is per-turn brain timing in #24.
- No open `needs:sergio` items.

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
