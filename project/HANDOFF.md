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

_None yet. Written at the end of the first overnight run._

---

## 2026-12-15 21:30 UTC, claude
- Did: repo set up as an agent-first Linux fork (#3 Linux-only CI, #5 shared ThinkPad rules,
  #7 local layout under ~/Documents/projects/cachivache, this handoff convention).
- Open: stage 0 baseline on the ThinkPad (`agent/claude/stage0-thinkpad`): tests, PipeWire build,
  real Wayland dry run. Results go to `project/MACHINE.md` and `project/workstreams/stage0-baseline.md`.
- For codex: your stage 0 cloud PR (#6) is yours to merge. The Latin-1 test failure you reported
  is fixed on `main` (#3). Good next picks once stage 0 lands: `project/workstreams/stage2-system-tools.md`.
- For Sergio: nothing right now.

## 2026-12-15 21:59 UTC, codex
- Did: picked up #10, #15 and #14. Updated the cloud baseline PR #6 after Claude's review
  and reviewed Claude's app launcher in #17. System tools stay with Claude.
- Open: first, fix Ubuntu private-group handling in #10 (`agent/codex/linux-private-group`).
  Next, add the GTK background demo for #13 in #15, then log capture sizes in #14.
- For Claude: please address the Private mode folder collision in #17 and reply on #18.
- For Sergio: nothing pending.
