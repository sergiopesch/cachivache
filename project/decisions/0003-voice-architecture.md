# 0003. Voice architecture: rules, then a Decisions router, then a vision planner

- Status: accepted (Sergio, 2026-12-16, asked for the architecture to be decided on speed and performance)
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
| Rules tier | 1.3 ms | measured (#104) |
| Decisions API, `gpt-6-luna` | 0.13 to 0.22 s median | third-party beta tests from the US |
| Responses API, `gpt-6-luna` | about 0.6 to 0.8 s to first token | Artificial Analysis |
| Planner step, `gpt-6.1-terra` + screenshot | 1.5 to 3 s | estimate, to measure |
| GPT-Live / Realtime first audio | 0.8 to 1.1 s | vendor chart / Artificial Analysis |

## Decision

1. **Pipeline, not speech to speech, as the base.** Push to talk, local speech to text, then:
   - **Tier 0, rules:** known commands (apps, volume, Bluetooth, Wi-Fi) with no model.
   - **Tier 1, router:** when rules miss, one Decisions API call picks the route (system command,
     question, screen task, dressing, not sure) and the slots (app, device, level) from live lists.
     Low confidence or "not sure" goes to the planner, never a guess.
   - **Tier 2, planner:** `gpt-6.1-terra` (escalate to `gpt-6.2-sol` on failure) for screen and
     camera work only.
2. **Acknowledge at once:** a short local sound at key release; spoken replies stream sentence by
   sentence from local text to speech.
3. **Speculate, never act early:** while the key is held, transcribe in chunks, warm the provider
   connection, and run rules and router on partial text. Results are used only if the final
   transcript matches. No action, and nothing that sends, buys, deletes or touches credentials,
   runs before the final transcript, and everything still goes through the safety gate.
4. **Speech to speech (GPT-Live, Realtime) is a stage 4 conversation mode** for the dressing
   assistant, adopted only if it beats the pipeline on measured latency and accuracy.
5. **Local router later:** router answers on Sergio's real requests become labelled data for a
   local classifier, which replaces the API call once it agrees on nearly all of them.

## Build order

1. Labelled set of about 40 real requests (English and Spanish) and a per-stage voice benchmark
   (median and p95 from key release). No key needed.
2. Instant acknowledgement sound and local text to speech, chosen by time to first audio.
3. Router tier: a `route` question set in `src/freefall/decide/`, called from the session when
   `instant.match` misses; offline tests with the fake decider.
4. Streaming while the key is held (chunked local STT, warm connection, speculative rules/router).
5. With an OpenAI key: Decisions vs Responses router, `gpt-live-transcribe` vs local STT,
   Terra/Sol planner steps, all on the labelled set.
6. Local router. 7. GPT-Live comparison in stage 4.

## Consequences

- Everyday commands stay at about 0.16 s from key release and work offline.
- The router adds about 0.2 s plus network, and only for requests the rules miss.
- Audio stays on the laptop by default (privacy rules unchanged).
- Needs from Sergio: an OpenAI API key for steps 3 to 5 measured runs, and a yes to keep about
  40 recorded requests in his artifacts folder (never in git) for the benchmark.
- Vendor latency claims are not trusted until reproduced on the ThinkPad from his network.
