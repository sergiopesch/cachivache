# Push to talk on Linux

- Stage: 1
- Status: open (starts after stage 0)
- Agent:
- Branch:
- Paths in scope: `clients/linux/`, `clients/core/`, `src/freefall/audio/`, `protocol/` (if needed)

## Outcome

Holding a global shortcut records from the default PipeWire microphone, the brain transcribes it
locally, and the request runs. Works on Sergio's desktop session.

## Done when

- [ ] Global shortcut through the GlobalShortcuts portal (Wayland) or XInput2 (X11)
- [ ] Mic open only while the shortcut is held
- [ ] Local speech-to-text (Parakeet or Whisper) by default; English and Spanish checked
- [ ] Offline tests with recorded WAV fixtures

## Stop during upload

- [x] Codex (`agent/codex/stop-audio-tail`, #151) verified that Stop discards
  buffered audio and ignores further chunks until `input.audio.end`. A client
  reusing the session must finish that recording with its end marker before
  starting another. An idle Stop leaves the next recording alone.
