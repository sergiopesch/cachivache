# System tools: apps, Bluetooth, audio

- Stage: 2
- Status: open (starts after stage 0)
- Agent:
- Branch:
- Paths in scope: `src/freefall/system/` (new), `src/freefall/commands.py`, `src/freefall/safety/`, `clients/core/src/plan.rs`

## Outcome

"Open Spotify", "connect my headphones" and "set volume to 30%" work by voice through typed tools,
not by clicking through settings.

## Done when

- [ ] `open` launches apps from .desktop files (gio / gtk-launch), with fuzzy name matching
- [ ] Bluetooth list, connect and disconnect over BlueZ D-Bus
- [ ] Volume and output device over PipeWire (wpctl)
- [ ] Every tool goes through the safety gate and respects dry-run
- [ ] Tests use a fake D-Bus; nothing touches real devices in CI
