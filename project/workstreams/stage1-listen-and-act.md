# Listen and act (Stage 1, rest of the stage)

- Stage: 1
- Status: open
- Agent: claude (step 4 tools, first part: Brave answers, branch agent/claude/web-answers)
- Branch:
- Paths in scope: `src/freefall/audio/`, `src/freefall/decide/`, `src/freefall/server/`,
  `src/freefall/instant*.py`, `src/freefall/safety/` (voice context only), the `--answers` wiring in
  `src/freefall/cli.py` and `src/freefall/config.py`, connection pooling in
  `src/freefall/providers/openai_responses.py`, search error reporting and the answers disclosure in `clients/core/src/{runner,session,protocol}.rs`
  and `protocol/freefall-protocol.v1.json` (session.created `answers`, `web_search`),
  `scripts/linux/bench-answers.py`, `TaskStore.retitle` in `src/freefall/tasks/__init__.py`, new
  `src/freefall/tools/` and `src/freefall/panel/`, `clients/linux/`, and their tests under
  `tests/` (the default Python suite only collects from there)

## Outcome

Sergio talks without holding a key; the assistant ignores rambling, acts on requests through
direct tools and shows the result on a local panel, with no voice back (ADR 0003). Push to talk
(`stage1-push-to-talk.md`) is the subtask that delivers the microphone path and stays as an
option; its spoken-replies step is dropped by ADR 0003.

## Done when

- [ ] Continuous listening with a visible mic indicator and a mute shortcut; nothing recorded to disk
- [ ] Local act-or-ignore gate: per-clause rules, local addressee check, local intent filter;
      rules do not act while another app is using the microphone
- [ ] Result panel (local, loopback only, prewarmed): transcript line, status, results, undo,
      "did you mean" chips, click-or-key confirmations
- [ ] Nothing dispatched before the utterance ends; a test checks that a later condition or
      correction ("... only if the meeting has ended") causes no earlier dispatch, and that no
      clause it covers runs after the pause when the condition is false or unknown; and a
      qualifier spoken after a pause long enough to end a VAD segment, inside the grace window,
      still stops the covered clauses
- [ ] Router input, and any cloud risk check Sergio opts into, holds only the accepted clause
      and permitted context; a synthetic mixed-utterance test (private aside, then a search)
      inspects every outbound payload, router and safety gate (the gate payload carries the
      chosen command and target, never the transcript)
- [ ] Hosted planner screenshots and accessibility text never show the panel's private content:
      test with the panel visible, a distinctive local-only card and the transcript line, and
      require a fresh frame after masking
- [ ] Benchmark from end of speech (median and p95): heard, rules command started, panel render;
      synthetic speech for repeat runs, including rambling that must be ignored
- [ ] Checked on the ThinkPad (GNOME Wayland): requests acted on, rambling ignored, mute works
- [ ] Tests added and `make test-brain` / `make test-linux` pass
