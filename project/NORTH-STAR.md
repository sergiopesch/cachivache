# North Star scoreboard

The wardrobe demo (ADR 0004 on ADR 0003) as steps in story order. **Each agent reads this
before every run, does its Next up, and updates its row (status, evidence) in the same PR that
lands the work.** No PRs only to update this file: the hourly director pass folds changes in.

**Progress:** 2 of 12 steps work on the laptop, 0 verified by Sergio (17 Dec 08:00 UTC; step 8 works spoken through the silent test mic on the installed app (ac0f5e7): products card in every run, first card 0.57 s after end of speech, down from 1.76 s at midnight. Steps 1-4 with sound wait for Sergio).

## The 10x bar (Sergio, 17 Dec 12:28 UTC)

"Make sure this is 10x better: speed, accuracy, design and UI and UX, end to end." Baseline is
his own first sessions on 17 Dec (09:08 and 10:27 UTC, installed app). "Now" is main 637c1b3,
installed at 12:25 UTC, measured with long, real-style spoken clips (Piper through Whisper on a
silent test mic, dry-run test brain running the installed code, 10 to 20 runs, median / p95 from
end of speech). A row is met only when Sergio's own session shows it; until then it says so.
Since 14:39 UTC the installed app is on 401c357 (rebuilt client, early web search on at his
choice); numbers marked "installed" come from that build. From outside, only the installed brain
can be driven (typed, with the launch token, commands acknowledged but not carried out): the
client's own path needs Super+T, so music, volume and the Playing card on the real app are
measured only in his own sessions. A "typed" Playing card time is the card's paint after a typed
request to the installed brain; it is not playback from Super+T to sound, which is unmeasured.

| Everyday path | Baseline (his sessions) | Now (test method in each row) | 10x target | Largest cost left |
| --- | --- | --- | --- | --- |
| Volume wording inside a longer sentence | 6.6 s through the planner | 0.23 s / 0.23 s, 20 of 20 | 0.5 s (met in checks) | end of speech to transcript (0.2 s) |
| "Play some music" | 13.1 s (router, planner, Spotify cold start) | command at 0.36 s / 0.39 s. Installed (#457): the client starts Spotify with the app, 1 s after it, window minimised (checked 22 s later; a flash before that is not ruled out) | 1.3 s to sound | time from the command to sound with Spotify already running: unmeasured (its sandbox refuses D-Bus calls from a test shell) |
| "Play house music" / an artist | did not work | search and command at 0.48 s / 0.62 s, 10 of 10. Installed brain, typed: Spotify search 0.42 and 0.69 s, Playing card painted at 0.44 and 0.74 s. The card now takes the real title, artists and cover once the app reports the new track (#466, five reads over 4.6 s, offline tests only) | 0.5 s to command, 1 s to sound | sound began about 3 s after the command in his 10:27 session: Spotify's own start of a new item |
| Weather for a listed city | messy card with history; 3.7 s web answer the night before | forecast card 0.23 s | 0.4 s (met in checks) | one Open-Meteo 503 gave a 3 s fallback |
| "And tomorrow?" / "what about Madrid?" | 14.4 s, planner opened a browser | 0.29 s / 3.3 s (the p95 is the 503). The last forecast is now kept 10 minutes per city and covers a failed refresh for 30 (#453); not yet re-measured spoken | 1.4 s (median meets it in checks, p95 does not) | typed as one line ("What's the weather in London? And tomorrow?") it is one web question, 2.0 to 3.5 s on the installed brain: only the spoken path splits it |
| Several requests in one go | whole 17.7 s utterance refused | 2 or 3 run in order, last done 0.22 s to 0.9 s | each within its own target | Whisper joining sentences into one question |
| Any other question (router and answer model) | 2 router errors shown as "ignored" | Was 4.9 s / 8.0 s with 3 of 10 router errors. Reasoning effort "none" (#442): long question 2.4 s / 3.7 s, 0 errors in 80. Early search on (#449, two brains side by side, 20 rounds): five web questions 2.5 s / 5.0 s against 3.1 s / 7.0 s, faster in 70 of 91 pairs, 46 % more search calls, no wrong answers, two thinner. Installed brain, typed: answers at 1.1 to 5.1 s, and 5 of 31 requests ended at the 4 s router limit in one slow minute | 1.5 s, no errors | the router call: 0.7 to 1.2 s at the median, 2.4 to 3.8 s at p95, and it sometimes never answers (#472 races a second call after 1.5 s; unmeasured) |
| "Let's buy some jackets in Zara" | 0 products | first product 0.26 s, card 0.33 s / 1.2 s, 10 of 10. With prices (#435, typed on a test brain at ff9f869, Channel3 UK): a garment not asked lately 1.0 s to the first priced item, 4 of 4 priced; a repeat 3 ms / 3 ms to all four priced, card ready 0.85 s / 0.88 s (n=5) | 1 s with every item priced (met in typed checks; not yet spoken, not yet on the installed app) | Channel3 takes 1 to 2.3 s for a garment it has seen lately and 5 to 10 s for one it has not; no stock per size from it |
| "Find me a black jacket" (no shop named: his three shops, #435) | went to the router; no price for Zara or Uniqlo, 3 of 12 items priced | typed, test brain at ff9f869: router skipped (0 ms). New garment (8 different, once each): first item 1.0 s, every Zara and Uniqlo item priced by 1.5 to 2.3 s, 8 of 8 cards. Repeat within 15 minutes (n=20): priced items 3 ms / 3 ms, 11 of 11 priced in 20 of 20, card ready 1.07 s / 1.46 s (waits for Burberry's pages). Installed app at 4cf4e92 (typed, 17 Dec 16:20 UTC, #468, #474, #482, #487): black jacket ready 1.0 to 1.5 s, 10 of 12 priced, a picture on every priced item, repeats one card with pictures at once; Burberry men's only (4 of 4 trench coats, was 1 of 4); Uniqlo hoodies 2 of 4 priced (was 0), sweatshirts 4 of 4; first grey hoodie card 2.2 s. After #493 (Burberry alone, test copy, n=18): 72 of 72 items priced (was 51), 0 wrong garments (was 6), search end 546 ms median / 1631 ms p95 (was 724 / 1205) | first item 0.5 s, every item priced by 1 s, right garment and men's only, with a picture | the product-data service's own answer time on a new garment; Uniqlo has only 2 hoodies and no leather shoes in the product data; Burberry gives no sizes to a plain request; a Burberry search with 3 withdrawn products needs a second round (1.6 s); colour is not checked ("grey hoodie" showed a black one); pictures on screen not yet seen by Sergio (#463) |
| Request inside a long ramble | 7 of 16 utterances refused as unclear | 16 s ramble: 10 of 10, 0.78 s / 0.89 s. Fixed set of 22 utterances (#458) spoken at 401c357: 16 matched; 4 refused because "um" was written "I'm" or "Un" and "Play house" as "Playhouse" before a second request (#471 reads those as said); 2 were Spanish lines in an English test voice | under 2 % of real requests refused | his own voice is unmeasured; a Spanish test voice is a download (his call) |
| Anything that still reaches the screen planner | 6.5 s to 14 s, wrong actions | 6.5 s, then a stop | never for a supported request; a clear notice card in 0.3 s otherwise | requests the router calls ACT with no direct tool |
| What he sees while it works | nothing until the result (music: 3 s of nothing) | "Playing…" card with the command; notice cards for refusals. A working card for every request that takes time (#448, #445): painted 11 to 29 ms after the send on the installed app (one of 20 at 101 ms), the result takes its place under the same id, Stop clears it in 0.33 s | something on screen within 0.1 s of every request | cards and states are Codex's (#261 and the 10x design issue) |

Accuracy bar: a fixed set of real-style clips (rambling, fillers, two or three requests, Spanish,
his own recordings once he allows keeping them) run on every install; 10x means at most 1 wrong or
refused request in 50, and no request silently dropped. Design and UX bar: see the Codex issue
linked from AGENTS.md "Current direction".

## The 100x bar (Sergio, 17 Dec 20:46 UTC)

"Make this 100x faster and 100x better UI and UX end to end." This sits above the 10x bar. The
honest position, measured from the end of his speech on the installed code (4cf4e92, silent
checks with a test voice; he has not spoken to the app since 10:27 UTC, so none of it is verified
by him):

| Everyday path | His baseline | Now | Gain | 100x of baseline | What is left, largest first |
| --- | --- | --- | --- | --- | --- |
| Volume wording | 6.6 s | 0.19 s | 35x | 0.07 s | speech to text 0.18 to 0.45 s; match 2 ms; command to ack 12 ms |
| "Play some music" | 13.1 s | 0.36 s to the command | 36x | 0.13 s | speech to text; then Spotify's own start to sound (unmeasured) |
| "Play house music" | failed | 0.51 to 0.57 s | – | 0.15 s | speech to text, then Spotify search 0.4 to 0.7 s |
| Weather, listed city | 3.7 s | 0.23 s; installed app ff3d1aa, typed: 0.34 s first, 18 ms repeat. With the forecast started at the pause (#519, test brains on the ThinkPad, 20 interleaved pairs, hands-free, median / p95 from end of speech, first lookup of the city): 571 / 995 ms on main, 473 / 857 ms with #519; followed by more talk 576 / 1203 ms, with #519 454 / 456 ms (12 / 13 ms after the 440 ms endpoint wait); "tomorrow" 574 / 888 ms, with #519 477 / 1218 ms. Early forecast reused 60 of 60. A repeat is 449 ms on both. One extra Open-Meteo call for a question taken back ("… Berlin? Never mind."), nothing shown or kept | 16x | 0.04 s | the 440 ms endpoint wait; a short question's only pause comes 0.3 s before the close, so a slow forecast (0.12 s median, 0.55 s p95, up to 1.6 s) still shows; a question inside one run-on sentence ("I was wondering what's the weather in Lisbon because…") is refused as unclear, 20 of 20 on both |
| Any other question | 3.7 s | 2.0 to 2.5 s. A direct answer (no web) shown as it is written (#527, test brains on the ThinkPad, typed, 20 interleaved pairs per question, median / p95 from the request): first words 586 / 893 ms on main, 311 / 423 ms with #527 (jet engine); 616 / 874 to 334 / 680 ms; 541 / 762 to 302 / 463 ms; a one-line sum 400 to 350 ms. The finished answer arrives when it did (586 ms both). 80 of 80 routed the same, every partial text a prefix of the next | 1.5x to 2x | 0.04 s | router 0.7 to 1.2 s, answer model's first text 0.3 to 2.3 s, search 0.2 to 1 s; about 8 % of router calls end at the 4 s limit in a slow minute |
| Black jacket, his three shops | 0 products | first item 1.0 s, repeat 3 ms | – | – | first lookup of a garment at the shops and Channel3 |
| Something on screen | nothing | working card painted 11 to 101 ms after it reached the stage host, 20 ms typical (stage arrival to paint, not from acceptance) | – | one frame, 16 ms, in the page | acceptance to paint, with the socket and the GTK queue, is not measured yet: #477 and #504 add it, pending an installed run |
| Hands-free end of speech | – | 450 ms of quiet before the utterance counts as finished; transcription already overlaps that wait (starts after 150 ms of quiet, #360) | – | 0 added | the endpoint wait itself, `hangover_ms` in `clients/linux/src/vad.rs`; nothing but transcription starts during it today |
| Lookups started on the words so far (#507, his yes at 20:54 UTC) | – | Not installed yet. Test brains on the ThinkPad, 20 interleaved pairs per clip, hands-free timing, median / p95 from end of speech: music request followed by a pause and more talk 714 / 1002 ms on main, 453 / 453 ms with #507; question followed by more talk 1557 / 2010 ms, with #507 932 / 1073 ms; a short request with nothing after it barely changes (768 to 615 ms, 1832 to 1796 ms). 360 of 360 right. Measured refs: branch fde38598 against main d02a321 (before #508). Early lookups reused by the request: Spotify 60 of 60, router call 60 of 60, web search 38 of 40 (the third question starts no early search). Calls: Spotify, Brave and router counts equal main on the requests that ran; answer model responses 39 against 38 and 39 against 36 on the two questions with an early search, 40 against 40 on the third. Withdrawn request ("Play some jazz. Never mind."): nothing ran on either, main sent nothing, the branch sent one Spotify search in 20 of 20 | – | 0 added after the endpoint | with #507 the command leaves 11 to 14 ms after the 440 ms endpoint wait, so that wait is now the whole cost of a music request; a short question still waits for the router and answer model |

Three things follow from the table.

1. **Speech to text and the endpoint wait are the cost left on every instant path.** Whisper base
   on the laptop's GPU takes 0.18 to 0.45 s. Hands-free it already runs during the 450 ms of quiet
   that end an utterance (from 150 ms in, and at every such pause inside a longer utterance), so
   what is left there is the wait itself; with the talk key held it only starts at release. The
   lever: use the words from each pause while he is still speaking, and decide the end of a
   complete command sooner. Target: instant commands within 50 ms of the end of the utterance.
   Nothing leaves the laptop for this, so it needs no decision.
2. **Everything that needs a hosted service can only get near 100x by starting before he has
   finished**: the Spotify search, the web search, the router call and the shop lookup, started on
   the words so far and thrown away if the sentence changes. That sends words he may go on to
   withdraw to a hosted service, which today's rule forbids (only the one accepted request clause
   leaves the laptop, #173). Sergio's decision, 17 Dec 20:54 UTC (card): **"Yes, start early"**,
   knowing that words he then takes back may already have gone to Spotify, the web search or the
   answer model (the router call is a call to that model and is included; shop lookups too). The
   rule is now: lookups may start on the words so far; nothing is acted on or
   shown until the request is complete and unchanged; a lookup for words he withdrew is dropped.
3. **A hosted answer has a floor around 0.3 s** for the model's first text. 100x on free
   questions is not reachable; the target is first text within 0.5 s of the end of speech (7x)
   and a slow or failed model call that never costs more than 1.5 s before a fallback answer from
   the search result itself. Racing a second identical call was measured and does not help (#472).

Without a decision: forecasts for his listed cities fetched in the background every 10 minutes so
a weather card never waits on the network; recent Spotify searches kept for the session; an
utterance that is already a complete instant command acted on after a shorter pause in hands-free.

Design and UX (Codex, #436 and its follow-up): every card on screen within one frame of its
data, nothing moves after it appears, three results readable at once, pictures present when the
card appears, and the same check on the installed window, not only in cloud WebKit.

## Next up

| Agent | Now | Done when | Queued behind it |
| --- | --- | --- | --- |
| Claude | The 100x bar, largest cost first. Installed on his app at 23:15 UTC on 17 Dec (ff3d1aa): lookups on the words so far (#507), repeated music with no search (#508), acceptance to paint on the working card (#504). Then: a listed city's forecast at the pause (#519) and a direct answer shown as it is written (#527; the installed app showed nothing for 2.6 s). Next: (a) a weather question inside a longer sentence ("I was wondering what's the weather in Lisbon because…"), refused 20 of 20; (b) the 440 ms endpoint wait for a complete instant command, measured on recordings before any change; (c) router replies that end at the 4 s limit in a slow minute | His own spoken session on ff3d1aa or later: music request with trailing talk under 0.5 s from end of speech, question with trailing talk under 1.1 s p95, `ahead: … reused` in the brain log, and no `ahead: started` after a Stop | 6. Unaltered studio cut-out (bench on synthetic images, then his photos) |
| Codex | 12. Liquid Glass design (#261) | Logo, icons, tray, status window and all cards restyled, now-playing card included, merged and shown on the ThinkPad | 7. 3D avatar (#180) |

## Waits on Sergio

- Steps 1-4 through the installed app with sound (music plays, volume moves, a real track for the now-playing card): first spoken try when he is at the machine.
- Spotify Premium yes or no (needed for "play X" through the Web API, #186).
- Step 6: Sergio said yes to the MODNet and BiRefNet lite downloads (07:56 UTC). The bench runs on synthetic images; edge quality needs his own photos.
- Step 5 (three-pose capture) needs the camera, and step 6 edge quality needs his own photos, so both wait for him.
- Nothing else blocks tonight's work: shop, answers, the stage checks and the studio model bench run silently.

## Steps

Status ladder: `not started` → `built` → `passes CI` → `works on laptop` (real path, on the
build the desktop app launches, with evidence) → `verified by Sergio`.

All times are from the end of Sergio's speech (or his tap) to the visible result, median on the
ThinkPad. **Stretch** is the 100x-direction goal: when a step meets its target, its next PR aims
at the stretch.

| # | Step | Owner | Status | Measured now | Target | Stretch | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Press-once listening (tap Super+T, VAD, act per request) | Claude | passes CI | Installed client build (76cebbf), dry-run brain, TTS through a silent remap source: 0.71 s volume, 0.69 s what's playing, ramble ignored at 0.61 s; not yet the app's own brain with sound | 1 s to action | 0.4 s | #277 |
| 2 | Music on, no Spotify window | Claude | passes CI | one-shot `--text` under systemd-run: 0.28 s warm, 0.73 s cold (+0.24 s speech to text); not yet through the installed app | 0.5 s | 0.15 s | #263, #194 |
| 3 | Volume down | Claude | works on laptop (exact phrases) | instant path 1 ms; natural phrasing now instant too (#279, silent test 0.99 s speech end to ✓) | 0.5 s | 0.15 s | #234, #237, #279 |
| 4 | Now-playing card | Claude and Codex | passes CI | instant `media now` path 0.3 s on the installed client (dry-run); card renderer with cover merged (#292), brain cover fetch in #301; real track pending (needs playback) | 0.5 s | 0.2 s | #267, #292, #301 |
| 5 | Hands-free three-pose capture | Claude (cards) | built (shutter logic) | – | 3 s for 3 shots, excluding the intentional 0.5 s hold and visible 3 s countdown per pose (kept: they are the user's safeguard) | 1.5 s | ADR 0004, #273, #281 |
| 6 | Unaltered studio cut-out | Claude (cards) | passes CI | – | 2 s | 0.5 s | #246, #249 |
| 7 | 3D avatar | Codex | built (spike) | [Three-view CPU check](../gpu-worker/README.md#comparing-nearby-outlines-in-bulk) 39.75 / 53.72 → 12.53 / 13.89 ms median / p95 (synthetic 303 × 543, #357). [Progress cleanup](../gpu-worker/README.md#progress-after-a-build) tested offline. [Saved cancellations](../gpu-worker/README.md#cancellation-and-saved-exceptions) retained 0/180 synthetic captures and 0/30 late results (#387). [Loopback job](../gpu-worker/README.md#loopback-job-api) 19.68 ms median, 44.01 ms p95 (synthetic masks). [Progress bursts](../gpu-worker/README.md#repeated-progress) delivered 50/50 jobs, up from 0/50. [WebGL 2](../gpu-worker/README.md#webgl-2-stage-probe) orbit, four overlap views and mask passed on cloud CPU. At 81,919 synthetic points, depth sorting fell from 7.9 / 10.6 to 2 / 2.6 ms median / p95 with 32-bit indices. Sorted frames took 77 / 109 ms (#370, WEBKIT_DISABLE_DMABUF_RENDERER=0). [Orbit controls](../gpu-worker/README.md#orbit-controls) matched every pixel for 35 four-angle bursts. Draws plus readback fell from 194 / 261 to 54 / 72 ms on the large cloud (#374). [Returning to Front and Back](../gpu-worker/README.md#returning-to-front-and-back) took 2 / 5 ms against 58.5 / 106 ms for fresh draws, including readback but excluding the frame wait (81,919 points, DMA-BUF enabled in the test setting, #381). No draws after cleanup in four WebKit runs. The offline avatar probe released its native WebView after masking in 8/8 runs (#502). [Mesh projection](../gpu-worker/README.md#matching-opposite-outlines) 57.39 / 62.94 → 40.41 / 47.13 ms for 18,432 synthetic triangles. [Early warm-up](../gpu-worker/README.md#starting-the-worker-early) 100.65 / 135.50 → 59.67 / 72.64 ms (two simulated 40 ms waits, 30 runs each). Closed warm-up handles retained 0/90 synthetic providers across success, failure and cancellation (#500). [Rig alignment](../gpu-worker/README.md#checking-alignment-across-poses) detected 5 mm drift across 150 synthetic poses (#350). GPU build pending | 30 s | 8 s | #180, #195 |
| 8 | Shop search and product cards | Claude and Codex | works on laptop (typed and spoken, silent mic) | Offline picture fetch for 12 items sharing six images took 15.79 / 17.95 ms median / p95, down from 27.21 / 28.33 ms (30 mock batches, 10 ms per response, #436). Cached rows survived a batch timeout. Installed app on 59f899b, typed, live Brave and UK shops, 22 runs: products in 22 of 22 ("trench coat" included, was 0 on Zara and Burberry); first product 0.32 s median, 0.98 s p95; whole search 0.78 s / 2.31 s (Burberry pages are the tail); all 22 cards painted on the stage, 26 ms median, 34 ms p95. Spoken on 7ae1196 through the silent test mic, 4 phrases x 5 runs: products card in 20 of 20 (was 11 of 20 on 2ec43aa), routing 0 ms, first card 1.02 s median, 1.11 s p95 after end of speech, products 1.71 s / 2.66 s, cards painted 23 / 35 ms; with unbuffered 20 ms capture (#340, same test): first card 0.86 s / 0.94 s, products 1.55 s / 2.30 s, Whisper gets the audio 0.64 s after end of speech (was 0.80 s); speech before the first frame (#347, same test): first card 0.78 s / 0.81 s, products 1.49 s / 1.97 s, Whisper gets the audio 0.56 s; transcription during the hangover (#360, installed app ac0f5e7, same test): first card 0.57 s / 0.77 s, products 1.32 s / 2.11 s, Whisper gets the audio 0.24 s, peek reused in 18 of 20 ; garment-first requests and UK prices in pounds from Channel3 (#435, typed on a test brain, ThinkPad, 17 Dec 13:30 UTC): every Zara and Uniqlo item priced on 8 of 8 new-garment cards (last price at 1.0 to 2.3 s) and 25 of 25 repeats (3 ms), before: 0 priced for Zara and Uniqlo. [Thumbnail counts](../assets/linux/stage/README.md#product-pictures) on the first eligible frame (#496, offline WebKit) matched an independent count in 60/60 updates, up from 37/60 at acknowledgement. All 12 synthetic pictures were present on that frame in 37/60 updates. Three successive renders of the same 12 pictures created 12 image objects per trial, down from 36 (30 synthetic WebKit trials, #506). A replacement card of another kind rejects a list count and keeps its own timer. Installed check pending | 3 s to first card | 1 s | #280, #285, #286, #261, #305, #307, #314, #319, #328, #333, #340, #347, #360, #435 |
| 9 | Image try-on | Codex | not started | – | 10 s per item | 3 s | ADR 0004 |
| 10 | Cloth physics drape | Codex | built (synthetic) | – | 20 s per garment | 5 s | #181, #227, #198, #257 |
| 11 | Catwalk finale | Codex | not started | – | 15 s to start | 5 s | ADR 0004 |
| 12 | Liquid Glass design | Codex | built (in progress) | ThinkPad Wayland, Radeon 780M (c529171, #324). Weather paint 33.3–33.6 ms median, 34.1–35.1 ms p95 (30 per theme and run). [Painted controls](../assets/linux/stage/README.md#painted-controls) passed contrast at both widths. WebKitWebProcess logged the narrow shutdown warning (#359). Products 26 / 33 ms (#313, 72 updates). [Seven GTK states](../clients/linux/desktop/README.md#status-window-check) passed on isolated GNOME Wayland and Xvfb. ThinkPad fixture (#346, 805010c) passed seven states and [keyboard focus](../assets/linux/stage/README.md#live-stage-window) at both widths, 33.5 ms median and 33.8–34.7 ms p95 for weather. Six tray icons passed GTK rendering at 16, 20 and 24 px in the cloud (#348). [Disconnect check](../assets/linux/stage/README.md#live-stage-window) on Xvfb reduced stale window openings from 30/30 to 0/30 (#355). After 30 ten-card bursts on Xvfb, pending timers fell from 30 to zero (#362). Focus after dismissal passed on Xvfb in WebKit at both widths in both themes (#366). Keyboard focus stayed on a visible card after 120/120 rail evictions on Xvfb, up from 0/120 (#383). The cached attention icon followed error and recovery on 30 private buses (#372). [Six unchanged rows](../clients/linux/desktop/README.md#recent-request-updates) took 0.21 / 1.68 ms to update on Xvfb, down from 2.99 / 5.69 ms excluding paint (#376). Idle request times updated in 30/30 Xvfb trials, up from 0/30 (#379). The GTK fixture passed both contrast modes on cloud Xvfb for Linux CI (#385). Ubuntu AppIndicators 59 resolved all six tray SVGs on private GNOME 48.7 Wayland after the path fix (#404). WebKit on cloud Xvfb kept the scroll position on 60/60 product updates across both widths and themes, up from 0/60, and after 96/96 timed notices, up from 0/96. Manual dismissal kept the last product visible 80/80 times, up from 0/80. Closing a second list restored the first position 96/96 times, up from 0/96 (#411). With earlier rows gaining or losing size labels, the sixth jacket stayed in place on 64/64 narrow WebKit updates, up from 8/64. On return from the rail it stayed in place on 48/48 updates, up from 0/48 (#498, offline). As shops added results, the [first jacket](../assets/linux/stage/shop-first.png) stayed still in 96/96 WebKit updates across both widths and themes, up from 0/96. Removing the outer shadow reduced median paint time for 11–12 items from 144–170 to 94–99 ms (p95 from 213–333 to 131–180 ms, 24 updates per theme and width on Xvfb, #498). In offline WebKit, 542/720 fresh shop pictures were attached in the first frame and 720/720 by the next. Local counts matched all 60 lists across both widths and themes. Installed measurements remain open on #506. Removing the entrance slide restored the scroll position in 64/64 offline WebKit checks, up from 48/64 at ff3d1aa. After six returns the sixth jacket moved 0 px, down from 24 px in both themes and widths. On #436 the first line, badge and focused Dismiss moved at most 1 px in 60/60 Working transitions, up from 0/60 at a41e36f (offline WebKit, five results, zero to two earlier cards, both widths and themes). Installed check pending under #506. Working card arrival to paint in cloud WebKit took 19 ms median and 31 ms p95 across 28 synthetic updates (#445). Live acceptance to paint remains unmeasured. The desktop kept Stop ahead of completion in 30/30 delayed-reader trials, up from 0/30 (#426, synthetic). [Weather, music and volume](../assets/linux/stage/README.md#live-stage-window) fitted together in 24/24 WebKit cases, up from 4/24 across both widths and themes (#455). In the [three-card check](../assets/linux/stage/README.md#live-stage-window), two artists and a wrapped album fitted beside weather and volume at both widths on Xvfb (#491). Dismiss stayed still on 48/48 narrow playlist-to-duet updates, up from 0/48. The [now-playing example](../assets/linux/stage/README.md#now-playing) kept the cover still on narrow Xvfb, down from an 11 px jump (#460). [Product rows](../assets/linux/stage/README.md#product-pictures) held their positions as inline JPEGs loaded in both themes and widths on Xvfb (#463). Long product names and variant details passed WebKit layout checks at both widths (#441). WebKit restored earlier cards after a speech notice (#438) and skipped superseded notices when closing newer results (#480) at both widths. When a result beat notice expiry, focus returned to the surviving control or the refreshed article on 48/48 narrow updates, up from 0/48. When a refusal reused the working card’s ID, Undo regained focus in 48/48 trials across both widths, up from 0/48. [Nine card comparisons](../assets/linux/stage/README.md#before-and-after) use the same data in both themes (#467). The stage counted a simulated 75 ms delivery delay in all 28 working card paints on Xvfb. Premature acknowledgements while a speech notice hid the card fell from 48/48 to 0/48 (#477). Volume, mute and unmute fitted alongside weather and music in 72/72 WebKit checks (#483). Growing answers kept the first line and Dismiss still in WebKit at both widths (#489), down from 80 px and 147 px of movement. On Xvfb, final quit released the native window, WebView, session and context in 20/20 trials at both widths, up from 0/10 on wide Xvfb (#261). The tray’s Quit command also released all four in 10/10 offline app runs with fake services (#502). On Xvfb all descendants exited successfully in 20/20 runs of the [Quit check](../clients/linux/desktop/tests/quit_helpers.py) against fdf2aa2 (0.1 ms median, 18.9 ms p95 to collect them after app exit). The installed helper warning remains open (#506). Installed ThinkPad panel and window checks pending | 50 ms | 16 ms (one frame) | #261, #265, #271, [wardrobe previews](../assets/linux/stage/README.md#wardrobe-previews) |
| – | Web answer (weather-style) | Claude | works on laptop | Installed app on 00c7843, typed: 2.1 s median, 3.2 s p95 (n=5), no failed answers. Typed bench (#297): London 1.8 s / 2.4 s; Madrid 1.5 s / 1.9 s; 0 of 50 answer calls failed (was 11 of 61). Left: answer model's first text 1.0-2.6 s plus search 0.4 s; spoken path not yet remeasured | 1.5 s | 0.6 s | #216, #253, #287, #297 |

## Standing speed item (both agents, every night)

Alongside Next up: measure your slowest step on the real path, find its largest remaining cost,
remove it, and land a PR with before and after median and p95 (20+ runs, command included). Update
"Measured now" in the same PR. Tonight: Claude takes end of speech to first action and the web
answer (3.7 s); Codex takes card paint and the avatar pipeline's slowest stage.

## Waiting on Sergio

- Spotify Premium yes/no (only "play X" by name needs it; #186, #188).

## Director pass (Claude, hourly)

Rebuild the table from merged PRs, issues and test logs. Claude's Now: the earliest step not yet
`works on laptop` that Claude owns, is unblocked, does not compete for the laptop with Codex's Now,
and is not waiting on Sergio. Codex's Now follows Sergio's explicit order instead (AGENTS.md
"Current direction"): #261 design first, then #180 avatar, then #181/#227 physics, then the rest;
skip one only while it is blocked. A step counts toward Progress only when the evidence shows the
installed desktop app launching the tested build in its own context (not a one-shot run). Never mark `works on laptop`
without real-path evidence on the build the app launches; never mark `verified by Sergio`
without his own words.
