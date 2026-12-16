# Push to talk on Linux (Stage 1 subtask)

- Part of Stage 1: the rest (continuous listening, mute, act-or-ignore gate, result panel) is in `stage1-listen-and-act.md` (ADR 0003). Push to talk stays as an option; cachivache never speaks back.
- Stage: 1
- Status: in progress (16 Dec)
- Agent: Claude
- Branch: agent/claude/voice-wav-input (step 1), agent/claude/voice-mic (step 2)
- Paths in scope: `clients/linux/`, `clients/core/`, `src/freefall/audio/`, `protocol/` (if needed), `src/freefall/server/session.py` (speech and dry-run error messages only)

## Outcome

Holding a global shortcut records from the default PipeWire microphone, the brain transcribes it
locally, and the request runs. Works on Sergio's desktop session.

## Steps

1. Spoken request from a WAV file: `--wav FILE` sends 16-bit PCM as `audio_in` frames and
   `input.audio.end`, like push to talk. Offline test against the real brain with fake STT.
2. Microphone: record from the default PipeWire source (`pw-record`, 24 kHz mono s16) only while
   asked, nothing written to disk.
3. Push to talk: a global shortcut (GlobalShortcuts portal on GNOME Wayland) in a long-running mode.
   `freefall-linux --push-to-talk --brain ws://127.0.0.1:8792/v1/session --mode background`:
   hold Super+T, speak, let go; Super+Escape stops. One shortcut session for every request.
4. ~~Spoken replies~~: dropped (Sergio, 16 Dec): no voice back. Results are shown on screen; actions go through direct tools and APIs first (see the architecture decision in #158).
5. Local STT on the ThinkPad: whisper.cpp server (Vulkan, ggml-base about 0.15 s a request) via
   `--stt whisper-local`. voco's Nemotron (English only) to be measured against it later.

## Done when

- [x] Global shortcut through the GlobalShortcuts portal (Wayland); X11 not yet
- [x] Mic open only while the shortcut is held
- [ ] Local speech-to-text (Parakeet or Whisper) by default; English and Spanish checked
- [ ] Offline tests with recorded WAV fixtures

## Stop during upload

- [x] Codex (`agent/codex/stop-audio-tail`, #151) verified that Stop discards
  buffered audio and ignores further chunks until `input.audio.end`. A client
  reusing the session must finish that recording with its end marker before
  starting another. An idle Stop leaves the next recording alone.
