# Speed: 10x faster, leaner and more accurate

- Stage: cross-cutting (runs alongside stages 0 to 2 overnight, then every stage)
- Status: open
- Agent: claude (client side), codex (brain side)
- Branch: one `agent/<agent>/speed-<topic>` branch per improvement
- Paths in scope: `clients/`, `src/freefall/`, `scripts/`, `tests/`

## Outcome

Sergio decided on 2026-12-15 that the assistant has to be "really really fast" and that we
should aim for 10x: 10x faster, 10x more efficient, 10x more accurate. Every stage builds on a
foundation that is measured, and the measurements show it getting faster.

## How we work on speed

1. **Measure first.** Every speed PR shows before and after numbers in its description: the
   median and p95 of at least 20 runs, on the same machine, with the command used. A change that
   only feels faster is not a speed PR.
2. **Aim for 10x, not 10%.** Look for the step that can be removed, cached, done once, done
   locally or done without a model. Small tweaks come after the big wins.
3. **Never trade away safety or accuracy.** The safety gate, dry-run and the privacy rules stay
   exactly as they are. A faster path that is less accurate is not done.
4. Numbers from the ThinkPad go in `project/MACHINE.md` under "Speed baseline".

## Where the time goes (to measure first)

A spoken command takes: speech to text, then the brain plans (a model call, or the instant
grammar in `src/freefall/instant.py` with no model), then the client captures and acts, then
the result is verified. `src/freefall/bench_live.py` already splits these clocks, but it is
macOS-only (it uses `say` and AX).

## Split

**Codex (brain side):**
- [ ] Port `freefall bench live` to Linux (WAV from a file or a Linux TTS instead of `say`,
      AT-SPI instead of AX) so we have one end to end number per stage.
- [ ] A per-turn timing log in the brain: STT, planner, model call (with tokens in and out),
      decision, ack.
- [ ] Widen the instant grammar to the stage 2 commands (open, volume, Bluetooth, Wi-Fi) so
      common requests never wait for a model. Target: under 50 ms from text to command line.
      Volume done: "set volume to 30", "louder", "mute" go from text to a checked line in
      7.7 us median, 10 us p95 (6,000 runs, cloud container).
- [ ] Cut the tokens per planning step (prompt size, element tables instead of full frames
      where possible), with the accuracy suite showing no loss.
- [ ] Make `make test-brain` faster, so both agents iterate quicker.

**Claude (client side):**
- [ ] A timing line per command in the Linux client: capture, encode, send, act.
- [ ] Capture and encode: frame size and format, reuse buffers, skip unchanged frames.
- [ ] AT-SPI tree reads: cache, depth limits, read only the target app.
- [ ] `open`: index the desktop entries once and refresh on change, instead of reading every
      file on each call.

## Done when

- [ ] Each item above has a merged PR with before and after numbers.
- [ ] `project/MACHINE.md` has a speed baseline from the ThinkPad and the latest numbers.
