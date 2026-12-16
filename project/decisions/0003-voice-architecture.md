# 0003. Voice architecture: listen, decide locally, act through tools, show the result

- Status: accepted (Sergio asked on 2026-12-16 for the architecture to be decided on speed and
  performance, then set the brief: no voice back, continuous listening, act only when there is
  something to act on, tools and APIs instead of human-style computer use, results shown visually;
  reviewed by Codex in #158)
- Date: 2026-12-16
- Full write-up with sources: https://claude.ai/artifact/2ppULJHYVsMacQ3t22Dam1

## Context

Sergio's brief, in short: he talks, possibly rambling; the assistant never speaks back; it acts
only when something he said is a request, as fast as a computer can (open or close windows, search
with an API such as Brave, show information, create things), and shows him the result in the most
intuitive visual way. It should not browse or click like a human would.

What already exists: the instant grammar (`src/freefall/instant.py`, `instant_linux.py`, 1.3 ms from
text to command with a dry-run client, #104); system tools for apps, volume, Bluetooth and Wi-Fi;
a continuous voice pipeline (`src/freefall/audio/voice.py`: energy VAD, partial and final STT, an
`addressed_to_agent` decision, and an upstream option to act on partial speech); a local heuristic
decider (`decide/local.py`); the Decisions API adapter (`decide/openai_decisions.py`); the vision
planner loop (`brain/loop.py`); local speech to text (whisper.cpp base 0.15 s, turbo 1.45 s on the
ThinkPad).

Latency evidence (vendor claim vs measured is kept apart in the write-up):

| Stage | Time | Evidence |
| --- | --- | --- |
| End of a spoken request (silence window) | 0.3 to 0.5 s | design choice, to tune on his speech |
| Local speech to text, whisper.cpp base | 0.15 s per utterance | measured on the ThinkPad |
| Rules tier | 1.3 ms | measured from text with a dry-run client (#104), not end to end |
| Decisions API router, `gpt-6-luna` | 0.13 to 0.22 s median | third-party beta tests from the US |
| Brave Search API | about 0.5 to 0.6 s mean | third-party Openbenchmarks boards, Sep and Oct 2026 |
| Vision planner step, `gpt-6.1-terra` | 1.5 to 3 s | estimate, to measure |

## Decision

1. **Continuous listening, everything decided on the laptop first.** The microphone is open only
   while a visible indicator shows it, with a mute shortcut; push to talk stays as an option. Local
   VAD cuts speech into utterances, local speech to text transcribes them, and audio never leaves
   the laptop. While another app is using the microphone (a call), continuous listening ignores
   everything: that is a terminal ignore, not a reason to try the router. Muting discards the
   unfinished utterance; it is never committed as an ordinary end of speech. Each committed
   utterance goes through an act-or-ignore gate:
   - **Rules match and the local addressee check passes:** act (tier 0, no model). Rules run per
     clause: in a compound sentence ("open Spotify and set the volume to 30") each matched part
     is handled by the rules, and only the unmatched rest goes to the router. Each unresolved
     clause is routed on its own when its turn comes (one router call per clause), so one reply
     never has to describe several actions. The router input is built after the local filter: it
     holds only the accepted clause and context that is allowed to leave the laptop, never ignored
     rambling, a private aside or a local-only clause. If the clause cannot be understood without
     excluded context, it is clarified locally on the panel instead. A synthetic mixed-utterance
     test (a private aside followed by a search) inspects the actual outbound payload. Clauses run strictly
     in spoken order: a later clause starts only after every earlier one has succeeded, whatever
     tier handles it, so "download the file, then turn off Wi-Fi" never disconnects first. If an
     earlier clause fails, is unclear or waits for a confirmation, the later ones do not run and are
     shown on the panel. Conditions are resolved before anything runs: a condition or correction
     anywhere in the utterance ("open Spotify and play jazz, only if the meeting has ended") is
     attached to every clause it could cover, and those clauses run only once it is known to be
     true. If the condition is false, unknown, or its scope is ambiguous, none of the covered
     clauses run and the panel asks. Every rules dispatch goes through the existing gated path
     (`Session.run_instant()`: dry run, safety gate, Stop), never straight to a system tool. The addressee check is local (a heuristic today, a
     small classifier later) and runs on every utterance, rules matches included, because "turn the
     volume down" can be said to another person. It must accept every command form the rules
     support: today `LocalDecider` scores "turn the volume down" at 0.3 because "turn" is not in its
     imperative list, below the 0.5 the voice pipeline needs, so the check is extended and tested
     against the full rules grammar with cloud routing off. Every reversible local change (volume, audio output, an app opened, a
     window focused) gets a one-click Undo on the panel. A search cannot be undone, because the
     query was already sent; its card offers Dismiss, labelled as such. If
     the benchmark shows false triggers, an optional "cachivache, ..." name prefix becomes the
     activation signal; that is Sergio's choice.
   - **Local intent filter fails** (no request verb or known tool word, English or Spanish): ignore.
     Nothing leaves the laptop, nothing is stored.
   - **Otherwise:** the router decides, if Sergio has turned the router on.
2. **Router (tier 1): one Decisions API call on the final utterance.** It answers independent
   questions together: is this addressed to the assistant, which tool, and the slots (app, window,
   query, device, level) from live lists. Low "addressed" probability: ignore silently. `not sure`
   or low tool confidence: show a small "did you mean ...?" chip on the result panel and act on
   nothing. The chip is answered by clicking it or by restating the whole request; a bare spoken
   "yes" is not carried over to the pending chip. A hard deadline (1.5 s including connect, to tune) and any error end the same way.
   Router commands go through the safety gate with their origin and the accepted clause as
   context, and never authorise themselves. The full utterance stays on the laptop: the gate's
   risk check runs locally for voice, and if Sergio ever opts it into a cloud checker, that
   checker gets the accepted clause and permitted context plus the chosen command and its
   resolved target, so it scores the action that will actually run; never the transcript.
3. **Tools and APIs first; GUI control last.**
   - Apps and windows: desktop launcher (exists); close and focus through the app's own interfaces,
     to be checked on GNOME Wayland.
   - Web and images: Brave Search API (web, images, news), rendered on the result panel; a link
     opens in the browser only when he asks.
   - Site searches: "on Google", "on YouTube", "in Maps" open that site's own search URL in the
     browser in one step, no clicking.
   - Information: computed locally or from an API and rendered (time, dates, conversions, facts).
   - System: volume, audio output, Bluetooth, Wi-Fi (exist).
   - Compound or creative requests ("find X and open it", "create this"): a text model with
     function tools (tier 2a), no screenshots. Every side-effecting function call it makes,
     including calls chosen after an earlier tool result, goes through dry run, the safety gate and
     the stop path on its own; approving the request does not approve the calls.
   - The vision planner that clicks and types (tier 2b, `gpt-6.1-terra`) runs only when no tool
     exists for the request. If it fails and a stronger model takes over, that model resumes from a
     fresh observation and the recorded outcomes of actions already dispatched; it never replays
     the original request from the start.
4. **A fast visual result surface instead of a spoken reply.** A local results panel, started once
   and kept ready, loopback only: the live transcript line, what it is doing, and the result
   (search cards, images, answers, created content), plus confirmations and "did you mean" chips.
   Results that belong in an app open in that app. Loopback keeps the connection local but not
   the pixels: before a hosted planner turn captures the screen, the panel hides all its private
   content (transcript line, local-only answer cards, confirmation details) from both pixels and
   the accessibility tree, and a fresh frame taken after masking is required before the hosted
   request; earlier frames are dropped. Tested with the panel visible and a distinctive local-only
   card on it.
5. **Act only on the final utterance, and only harmless things without asking.** Nothing is
   dispatched before the utterance ends at a pause (the silence window), because words still to
   come can qualify or correct anything said before them: "open Spotify and play jazz only if the
   meeting has ended" qualifies both actions, and no stable prefix can rule that out. A VAD pause
   is only a transcription boundary: a qualifier or correction that starts within a short grace
   window after it ("... only if", "wait", "no") joins the same request and cancels clauses not yet
   run. A qualifier said after a longer pause is accepted as too late, which is the price of
   speed: Undo covers reversible local changes and risky actions wait for a click anyway. The
   grace window is tuned against latency in the benchmark. While he is
   still speaking, local work may be prepared (rules parsed, app lookups, connections warmed), but
   nothing runs and nothing is sent. Each utterance is one cancellable request: its transcript,
   clauses, pending router replies and tool calls all belong to it, and Stop discards every part
   not yet run. The request records which clauses already ran, so nothing runs twice (the current
   single `_fired` flag in `audio/voice.py` is replaced). Upstream's
   option to act on a model's guess from partial speech stays off. Automatic actions are limited to opening, showing,
   searching and reversible system settings. Closing a window uses the app's normal close, so
   unsaved work still prompts. Anything that sends, buys, deletes or touches credentials asks on the
   panel every time, confirmed by click or key, never by a spoken "yes" (a TV or another person
   could say it). For voice requests this confirmation does not depend on the session's confirm
   setting: today `WireGate` inherits that setting and `SafetyGate.ordered_verdict()` turns most
   confirmations into allows when it is off (Drive and Background modes), so voice requests force
   it on for these actions, and deny them if the panel cannot ask.
6. **Cloud is opt-in per step.** The router, search, text model, vision planner, the planner's
   own decider calls (`target`, `step_done`, `needs_replan`, which today share `Config.decider`
   through `Session.brain()`), cloud speech and the safety gate's own risk check each run only when
   Sergio has picked them and the panel shows it; otherwise they use the local decider. Today `Config.decider` defaults to `openai:gpt-6-luna` and `SafetyGate.risk()` sends the
   action, context and frame to it; voice requests use the local risk checker unless he separately
   selects a hosted one. With cloud off, rules and local tools still work. Session history
   (Memory) records each voice request's cloud permission; entries handled only on the laptop are
   left out of any hosted prompt later (today `Session.run_instant()` stores them and
   `Session.brain()` adds history to the planner prompt).
7. **Speculate only locally.** While he speaks: streaming local transcription, local rules on
   partial text, a warm connection to opted-in services (no content sent), and the search query
   prepared locally. A query goes to Brave only after the request is accepted (rules plus the
   addressee check, or the router), since a discarded result cannot undo sending it.

## Thought experiments behind this choice

Eight scenarios were walked through four designs (local first, cloud first with one chat model,
a live voice model such as GPT-Live, local only); the table with estimated times is in the
write-up. Local first wins or ties in all eight. In short:

- A request buried in a 20 s ramble: local first acts at the next pause after it (people pause
  often, and the silence window is 0.3 to 0.5 s), sending nothing else; cloud first uploads the
  ramble; a live voice model uploads all audio.
- "Open the clock": about 0.6 s vs 1.6 s (cloud first) vs 1 to 1.3 s (live voice).
- "Find me pictures of X" or "X on Google": about 0.8 s to results when the rules accept the
  search, about 1.3 s when the router has to, vs about 2.2 s cloud first; clicking through a
  browser takes several seconds.
- Misheard request: a "did you mean" chip and no action, instead of a model guessing and acting.
- No network: rules and local tools keep working; cloud first and live voice stop entirely.

They added three rules to the design: splitting
compound sentences, URL tools for site searches, and click-or-key confirmation. They also showed
the main open risk: a TV or another person saying a valid command passes every text check, so
automatic actions stay harmless and reversible until a speaker check exists.

## Latency targets (from the end of the spoken request)

These are targets, not measurements; the end-to-end path is measured on the ThinkPad.

- **Heard:** the panel shows the transcript line. Target under 0.3 s.
- **Rules command started** (open an app, volume): under 0.7 s, most of it the silence window.
- **Router command started:** under 1 s.
- **Search results visible:** under 1.5 s (Brave after the request is accepted, render under 0.05 s).
- **Vision planner first action:** under 4 s, rare by design.

## Dropped from the earlier plan

- Spoken replies, local text to speech and the acknowledgement sound (now visual).
- GPT-Live and Realtime speech to speech as a stage 4 mode: there is no voice back to speak.
- Spoken clarifying questions (now a chip on the panel, or silence).
- Push to talk as the main mode (kept as an option).
- Browsing and clicking through websites as the default for web tasks (replaced by APIs).

## Build order

1. Benchmark from end of speech, per stage, median and p95, for the endpoints above. Repeat runs
   use synthetic speech and text labels, including rambling that must be ignored. Accuracy on his
   own voice is measured live in a hardware session: recordings and transcripts exist only for that
   session and are scored during it; only scores and timings are kept by default.
2. Result panel (local, prewarmed) with the transcript line and the listening indicator.
3. Act-or-ignore gate: final utterances only, per-clause rules, local intent filter,
   mute shortcut.
4. Tools: Brave web and image search rendered on the panel; site search URLs; window close and
   focus on GNOME Wayland; local information cards.
5. Router tier with addressed, tool and slot questions; offline tests with the fake decider.
6. Tier 2a text model with function tools for compound and creative requests.
7. Later: speaker check so only Sergio's voice can trigger actions; a local router trained on
   synthetic phrasings (his real requests only with his opt-in).

## Documents this supersedes

`project/GOAL.md` and `project/ROADMAP.md` (stages 1 and 3) promised spoken replies and spoken
feedback; they are updated in the same PR to the visual-only design. Stage 1's remaining checks
(continuous listening, mute, act-or-ignore gate, result panel) are in
`project/workstreams/stage1-listen-and-act.md`; `stage1-push-to-talk.md` is the push-to-talk
subtask, and its spoken-replies step is dropped (that file is being edited in #154, so its owner
updates it there).

## Consequences

- Most requests are decided on the laptop; the silence window, not a model, becomes the largest
  wait, so it is the first thing to tune.
- Rambling and background talk cost nothing and leave nothing behind unless they pass the local
  filter and he has turned on the router.
- New outside services: a Brave Search API key (and OpenAI for the router and text model), each a
  separate opt-in.
- Implementing this changes defaults outside the voice code (the risk check for voice requests
  becomes local; acting on partial speech stays off). Those changes get their own PRs.
- Vendor and third-party latency figures are not trusted until reproduced on the ThinkPad.
