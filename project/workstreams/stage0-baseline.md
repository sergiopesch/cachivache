# Run upstream Freefall on Sergio's desktop

- Stage: 0
- Status: done (background mode follow-up in #13)
- Agent: claude
- Branch: `agent/claude/stage0-thinkpad`
- Paths in scope: `project/MACHINE.md`, `clients/linux/` (fixes only)

## Outcome

The brain and `freefall-linux` run on Sergio's real session in dry-run: first with the fake
model, then with a real model, and the stop shortcut works.

## Done when

- [ ] `make venv && make test-brain` passes on the machine (1762 passed, 20 failed: 19 are #10, 1 needs the Latin-1 locale, #11)
- [x] `make test-linux` passes (27/27); `make test-clients` passes (115/115)
- [x] `cargo build -p freefall-linux --features pipewire` builds (libpipewire 1.6.2, libclang 18)
- [x] `freefall-linux --fake --text "show me a dry run"` works against a local brain (5/5 ok)
- [x] Full-screen capture works on the real session: GNOME ScreenCast portal + PipeWire, eDP-1 3072x1920, dry run 5/5 ok
- [x] Stop shortcut bound through the GlobalShortcuts portal (Super+Escape, "Stop Freefall")

## ThinkPad run, 2026-12-15 (claude)

Worktree `worktrees/claude-stage0-thinkpad-run`, logs in `artifacts/claude/stage0-thinkpad-run/`.

- Toolchains: Rust 1.98.1 (clippy, rustfmt, msvc target) via rustup; `.venv` on Python 3.12.13 from uv
  with `dev,voice`. No sudo used.
- Brain: 1816 tests, 1762 passed, 20 failed, 34 skipped. 19 failures are `test_chatgpt_provider.py`
  ("could not find a trusted Codex CLI"), caused by Ubuntu's umask 002 and `_safe_owner` only
  trusting macOS group ids: handed to Codex in #10. All 19 pass under `umask 022`. The 20th is the
  Latin-1 locale test (locale not installed).
- Linux client: 27/27; all client tests end to end with the real brain: 115/115.
- Fake end to end: session `freefall/0.2`, five `ok=true`, "This is a dry run. I plan every click and
  key, and post nothing."
- Wayland (after Sergio installed libpipewire-0.3-dev, #11): PipeWire build clean; real dry run
  against the fake brain chose the ScreenCast portal, shared display 1 (eDP-1, 3072x1920), five
  `ok=true`, exit 0. GlobalShortcuts bound `freefall-stop` to Super+Escape. GNOME filed it under the
  launching app's id (it ran from inside the Claude app), so Freefall needs its own app id when
  packaged.
- Background mode: screen share and session started, then "timed out before the task ended" after
  the default 30 s. Most likely no AT-SPI tree, because GNOME `toolkit-accessibility` is off (#13).
- Gaps found: the client does not log the captured frame size (#14).
