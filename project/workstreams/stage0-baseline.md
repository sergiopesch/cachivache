# Run upstream Freefall on Sergio's desktop

- Stage: 0
- Status: claimed
- Agent: claude
- Branch: `agent/claude/stage0-thinkpad`
- Paths in scope: `project/MACHINE.md`, `clients/linux/` (fixes only)

## Outcome

The brain and `freefall-linux` run on Sergio's real session in dry-run: first with the fake
model, then with a real model, and the stop shortcut works.

## Done when

- [ ] `make venv && make test-brain` passes on the machine
- [ ] `make test-linux` passes; `cargo build -p freefall-linux --features pipewire` builds
- [ ] `freefall-linux --fake --text "show me a dry run"` works against a local brain
- [ ] Full-screen capture works on the real session (Wayland portal or X11), recorded in `MACHINE.md`
- [ ] Stop shortcut verified; any failure written up as an issue with logs
