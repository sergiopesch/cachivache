# System tools: apps, Bluetooth, audio

- Stage: 2
- Status: claimed (app launching in progress; Bluetooth and audio next)
- Agent: claude
- Branch: `agent/claude/open-apps` (apps), later `agent/claude/system-tools`
- Paths in scope: `src/freefall/system/` (new), `src/freefall/commands.py`, `src/freefall/brain/prompt.py` (the system-tool lines of the Linux planner prompt), `src/freefall/instant*.py`, `src/freefall/safety/`, `src/freefall/server/` (dispatch, session), `clients/core/`, `clients/linux/`, and the `x-client-errors` / `x-observed-via` lists and examples and the `media.mpris` capability in `protocol/freefall-protocol.v1.json` (also `CAPABILITIES` in `clients/core/src/protocol.rs`) for the errors and `via` values these tools return, and their tests in `tests/` (`test_commands.py`, `test_instant.py`, `test_server.py`, `test_gate_wifi.py`, `test_companion.py`, `test_brain.py`, `test_background_recovery.py` and any `test_system_*.py`), plus the Stage 2 status lines in `project/workstreams/speed.md`

- Music (#186, Claude, `agent/claude/music`): `media play|pause|toggle|next|previous` and `media open "spotify:…"` over MPRIS to the Spotify app; instant phrases on clients that advertise `media.mpris`.

## Outcome

"Open Spotify", "connect my headphones" and "set volume to 30%" work by voice through typed tools,
not by clicking through settings.

## Done when

- [x] `open` launches apps from .desktop files (`gio launch`) and opens XDG folders (`gio open`); exact-name matching on id, Name, localized Name, GenericName and Exec, ambiguous names refused (PR for `agent/claude/open-apps`)
- [x] Bluetooth connect and disconnect over BlueZ D-Bus: `bluetooth connect|disconnect "Name"`, paired devices only (by name, kind such as "headphones", or a word of the name), never pairs or powers the adapter; instant phrases on Linux ("connect my headphones")
- [x] Volume over PipeWire (`wpctl`): `volume N|+N|-N|mute|unmute` lines, capped at 100%; instant phrases on Linux ("set volume to 30", "volume up", "louder", "mute") with no model call
- [x] Output device selection: `volume output "Name"` picks a sink from `wpctl status` by name or kind ("headphones" = the Bluetooth sink, "speakers", "TV"), then `wpctl set-default`; unclear names fail and list the outputs; instant phrases on Linux ("switch the audio to my headphones", "play the sound through the TV")
- [x] Wi-Fi over NetworkManager (`nmcli`): `wifi on|off|disconnect` and `wifi connect "Name"` for saved networks only (never creates a connection, scans or asks for a password); Stop undoes a change already made, also one that finished just before Stop was read (output switch and Bluetooth too); a failed or stopped join brings back the network it replaced; disconnect uses `device disconnect` so the adapter does not hop to another saved network; hotspot profiles are never joined; a join is refused when the computer has more than one Wi-Fi adapter; instant phrases on Linux ("turn off the wifi", "connect to the Office wi-fi")
- [x] Every tool goes through the safety gate and respects dry-run: `open`, `volume`, `bluetooth` and `wifi` are mutating system verbs, refused in Guide mode, planned without acting in dry-run (device names left out), and never sent by scripted fixture planners outside dry-run (`SYSTEM_VERBS`); Stop cancels Bluetooth and output switches (#48, #51, #60)
- [x] Tests use a fake D-Bus; nothing touches real devices in CI: Bluetooth runs against a fake BlueZ on a private bus, volume and output selection against a fake `wpctl` script. A real-hardware pass on the ThinkPad is still to do (needs Sergio there)
- [x] Codex (`agent/codex/stop-undo-warning`, #130) routes a late Stop warning to the original task and to Live’s `say` channel when applicable. Esc still ends Live. Local display when the client exits before the reply remains open (#80).
- [x] Codex (`agent/codex/wifi-late-refusal`, #418) tested Wi-Fi Stop against a late join and permanent rollback refusal using explicit state changes in the fake nmcli (#413, #416).
