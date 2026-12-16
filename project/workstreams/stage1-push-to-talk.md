# Push to talk on Linux

- Stage: 1
- Status: in progress (16 Dec)
- Agent: Claude
- Branch: agent/claude/voice-wav-input (step 1)
- Paths in scope: `clients/linux/`, `clients/core/`, `src/freefall/audio/`, `protocol/` (if needed)

## Outcome

Holding a global shortcut records from the default PipeWire microphone, the brain transcribes it
locally, and the request runs. Works on Sergio's desktop session.

## Steps

1. Spoken request from a WAV file: `--wav FILE` sends 16-bit PCM as `audio_in` frames and
   `input.audio.end`, like push to talk. Offline test against the real brain with fake STT.
2. Microphone: record from the default PipeWire source (`pw-record`, 24 kHz mono s16) only while
   asked, nothing written to disk.
3. Push to talk: a global shortcut (GlobalShortcuts portal on GNOME Wayland) in a long-running mode.
4. Spoken replies: play `voice_out` frames (`pw-play`), Stop silences them.
5. Local STT on the ThinkPad (Parakeet v3, Python 3.12 venv), English and Spanish checked.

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
