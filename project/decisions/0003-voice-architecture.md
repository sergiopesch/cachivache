# 0003. Voice architecture: rules, then a Decisions router, then a vision planner

- Status: accepted (Sergio asked on 2026-12-16 for the architecture to be decided on speed and performance; reviewed by Codex in #158)
- Date: 2026-12-16
- Full write-up with sources: https://claude.ai/artifact/2ppULJHYVsMacQ3t22Dam1

## Context

Sergio wants the assistant "really really fast" and asked whether a decision model should be the
first layer, with another model executing. Most parts already exist: the instant grammar
(`src/freefall/instant.py`, `instant_linux.py`, 1.3 ms median from text to command, #104),
the Decisions API adapter (`src/freefall/decide/openai_decisions.py`), the planner loop
(`src/freefall/brain/loop.py`), Live mode (`src/freefall/live/`, OpenAI Realtime, Gemini Live)
and local speech to text (whisper.cpp base 0.15 s, turbo 1.45 s on the ThinkPad).

Latency evidence (vendor claim vs measured is kept apart in the write-up):

| Stage | Time | Evidence |
| --- | --- | --- |
| End of speech, push to talk | about 0 s | key release |
| End of speech, hands-free | 0.3 to 0.7 s | typical silence windows, to measure |
| Local speech to text, whisper.cpp base | 0.15 s | measured on the ThinkPad |
| Rules tier | 1.3 ms | measured from text with a dry-run client (#104), not from key release |
| Decisions API, `gpt-6-luna` | 0.13 to 0.22 s median | third-party beta tests from the US |
| Responses API, `gpt-6-luna` | about 0.6 to 0.8 s to first token | Artificial Analysis |
| Planner step, `gpt-6.1-terra` + screenshot | 1.5 to 3 s | estimate, to measure |
| GPT-Live / Realtime first audio | 0.8 to 1.1 s | vendor chart / Artificial Analysis |

## Decision

1. **Pipeline, not speech to speech, as the base.** Push to talk, local speech to text, then:
   - **Tier 0, rules:** known commands (apps, volume, Bluetooth, Wi-Fi) with no model. Works with
     every cloud step turned off.
   - **Tier 1, router:** when rules miss, one Decisions API call on the *final* transcript picks the
     route and the slots (app, device, level) from live lists. Routes:
     - `system` with enough confidence: a command, which goes through the safety gate like any
       other, carrying Sergio's original words and its origin (router). The router's answer never
       authorises itself; confirmations are asked exactly as for a planner command (Wi-Fi included).
     - `question`: a short text answer from a text model, no screenshot.
     - `screen` or `dressing` with enough confidence: the vision planner.
     - `not sure`, or any route below its threshold: ask Sergio a short clarifying question
       ("did you mean ...?") and act on nothing. Vision is never the fallback for uncertainty.
     - The router call has a hard deadline (1.5 s including connect, to tune from measurements).
       On timeout, HTTP error or no connection, the assistant says locally that it could not
       understand the request in time, asks him to repeat or rephrase, and acts on nothing.
   - **Tier 2, planner:** `gpt-6.1-terra` (escalate to `gpt-6.2-sol` on failure) for screen and
     camera work only.
2. **Cloud is opt-in per step.** Keeping speech to text local does not keep the transcript local:
   the router posts text, and the planner posts screen or camera frames. Each hosted step (router,
   text answers, planner, escalation, cloud speech, and the safety gate's own risk check) runs only
   when Sergio has picked a cloud model for that step and the UI shows it, as the safety rules
   require. Today `Config.decider` defaults to `openai:gpt-6-luna` and `SafetyGate.risk()` sends the
   action, context and frame to it; voice requests use the local risk checker unless Sergio
   separately selects a hosted one. With cloud off, the fallback is
   rules plus a spoken "I can only do system commands offline right now", and a local planner where
   one is configured.
3. **Acknowledge at once:** a short local sound at key release; spoken replies stream sentence by
   sentence from local text to speech.
4. **Speculate locally, never act early.** While the key is held: chunked local transcription,
   local rules on partial text, a warm TLS connection to an opted-in provider (no content sent),
   and a frame grab kept in memory. Nothing hosted sees partial speech: the router is called only
   after release, after a Stop check, and only when the final text missed the rules. No action, and
   nothing that sends, buys, deletes or touches credentials, runs before the final transcript, and
   everything still goes through the safety gate.
5. **Speech to speech (GPT-Live, Realtime) is a stage 4 conversation mode** for the dressing
   assistant, adopted only if it beats the pipeline on measured latency and accuracy.
6. **Local router later, only with Sergio's yes.** Training a local router needs labelled examples
   of his real requests. None are stored by default; collecting them (text and route only, no
   audio) needs his explicit opt-in, and synthetic phrasings come first.

## Latency targets and how they are measured

Two endpoints, both from key release, reported separately:

- **Acknowledged:** the acknowledgement sound starts. Target under 0.1 s.
- **Done:** the client confirms the action ran (or the first word of a spoken answer).
  Targets: under 0.3 s for rules, under 0.7 s for router requests, first planner action under 4 s.

These are targets, not measurements. The 1.3 ms rules figure (#104) starts from text with a
dry-run client; the real path also includes audio flush, connecting to the brain and waiting for a
frame, which must be measured end to end on the ThinkPad.

## Build order

1. A voice benchmark with per-stage median and p95 for both endpoints above. Repeat runs use
   synthetic audio (local text to speech) and text labels only. Accuracy on Sergio's own voice is
   measured live during a hardware session: recordings and transcripts exist only for that session
   and are scored during it; only scores and timings are kept by default. Keeping transcripts is a
   separate choice for Sergio. No key needed.
2. Instant acknowledgement sound and local text to speech, chosen by time to first audio.
3. Router tier: a `route` question set in `src/freefall/decide/`, called from the session when
   `instant.match` misses on the final text; clarify path for `not sure`; offline tests with the
   fake decider.
4. Local speculation while the key is held (chunked local STT, local rules, warm connection).
5. With an OpenAI key and cloud picked for the step: Decisions vs Responses router,
   `gpt-live-transcribe` vs local STT, Terra/Sol planner steps, on synthetic and live inputs.
6. Local router (only with Sergio's opt-in for labelled examples). 7. GPT-Live comparison in stage 4.

## Consequences

- Everyday commands stay local and work offline; the target is under 0.3 s from key release.
- The router adds about 0.2 s plus network, only for final transcripts the rules miss, and only
  when Sergio has turned that cloud step on.
- Audio and camera frames stay on the laptop by default (privacy rules unchanged); no recordings,
  transcripts or personal request labels are kept by default.
- Implementing this changes a default outside the voice code: the risk check for voice requests
  becomes local unless a hosted checker is picked. That change gets its own PR on the safety gate.
- Needs from Sergio: an OpenAI API key and his choice of which steps may use it; a hardware
  session where he speaks the test requests live.
- Vendor latency claims are not trusted until reproduced on the ThinkPad from his network.
