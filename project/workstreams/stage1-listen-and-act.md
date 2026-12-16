# Listen and act (Stage 1, rest of the stage)

- Stage: 1
- Status: open
- Agent:
- Branch:
- Paths in scope: `src/freefall/audio/`, `src/freefall/decide/`, `src/freefall/server/`,
  `src/freefall/instant*.py`, new `src/freefall/tools/` and `src/freefall/panel/`, `clients/linux/`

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
- [ ] Benchmark from end of speech (median and p95): heard, rules command started, panel render;
      synthetic speech for repeat runs, including rambling that must be ignored
- [ ] Checked on the ThinkPad (GNOME Wayland): requests acted on, rambling ignored, mute works
- [ ] Tests added and `make test-brain` / `make test-linux` pass
