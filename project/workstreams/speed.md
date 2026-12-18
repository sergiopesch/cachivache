# Speed: 10x faster, leaner and more accurate

- Stage: cross-cutting (runs alongside stages 0 to 2 overnight, then every stage)
- Status: open
- Agent: claude (client side), codex (brain side)
- Branch: one `agent/<agent>/speed-<topic>` branch per improvement
- Paths in scope: `clients/`, `src/freefall/`, `scripts/`, `tests/`

Codex is isolating lookup expiry from runner load in `tests/test_ahead.py`
on `agent/codex/speed-lookup-expiry` after the #541 integration run.

## Outcome

Sergio decided on 2026-12-15 that the assistant has to be "really really fast" and that we
should aim for 10x: 10x faster, 10x more efficient, 10x more accurate. Every stage builds on a
foundation that is measured, and the measurements show it getting faster.

## How we work on speed

1. **Measure first.** Every speed PR shows before and after numbers in its description: the
   median and p95 of at least 20 runs, on the same machine, with the command used. A change that
   only feels faster is not a speed PR.
2. **Aim for 10x, not 10%.** Look for the step that can be removed, cached, done once, done
   locally or done without a model. Small tweaks come after the big wins.
3. **Never trade away safety or accuracy.** The safety gate, dry-run and the privacy rules stay
   exactly as they are. A faster path that is less accurate is not done.
4. Numbers from the ThinkPad go in `project/MACHINE.md` under "Speed baseline".

## Where the time goes (to measure first)

A spoken command takes: speech to text, then the brain plans (a model call, or the instant
grammar in `src/freefall/instant.py` with no model), then the client captures and acts, then
the result is verified. On macOS, `src/freefall/bench_live.py` compares Live and the planner.
On Linux, `src/freefall/bench_linux.py` measures the offline planner path below.

### Linux planner baseline

Use a source checkout with the brain installed (`make venv`), Xvfb, xauth, dbus-run-session,
AT-SPI and GTK 3 for `/usr/bin/python3` (or set `FIXTURE_PYTHON` to a Python with GTK 3).
Supply a non-silent 24 kHz mono PCM16 WAV.

```sh
cargo build --release --locked --manifest-path clients/Cargo.toml -p freefall-linux
.venv/bin/freefall bench live --modes planner --planner fake:gtk-fixture \
  --wav request.wav --runs 20 --pause 0 --json .scratch/linux-planner.json
```

The benchmark starts its own Xvfb display and D-Bus session. Each run uses a fresh GTK
fixture and the real Linux client in Private background mode. The WAV is paced through
the brain's audio input. Fake transcription always requests the GTK demo. The scripted
planner uses AT-SPI controls to enter `Freefall` and press the button once. A run counts
only after four successful replies and independent verification of the field and counter.
No microphone, real desktop or hosted model is used. The JSON contains timings only
plus the selected fake provider names.

Compare median and p95 from speech end to the first acknowledged action and verified
result. Speech start to verification includes playback. Fixture startup is excluded.
This measures local pipeline overhead. Real speech recognition, model latency and the
Live backend still need separate measurements.

## Split

**Codex (brain side):**
- [x] Codex (`agent/codex/speed-studio-fixture`, #24) generates seeded
      RGB noise in bulk. Over 20 cloud runs at 640 × 480, fixture median/p95
      fell from 272.6/310.6 ms to 4.0/7.3 ms. The one-pixel tamper test
      fell from 297.4/337.6 ms to 21.8/33.1 ms. Only test setup changed.
- [x] Codex (`agent/codex/speed-live-mask-test`, #24) waits for Live to skip
      the unstamped and stale frames separately before supplying a fresh one.
      The stage masking test took 0.101 s median and 0.120 s p95, down from
      1.521 s and 1.540 s over 20 offline runs per version. Production frame
      timing and privacy checks are unchanged.
- [x] Codex (`agent/codex/speed-search-deadline`, #24) advances the
      test clock by 80 ms per search. The second search must time out
      under one 100 ms budget. Over 20 runs the test median / p95 fell
      from 152.33 / 153.90 ms to 0.36 / 0.63 ms. Giving the retry a fresh
      budget, skipping it or repeating the same query all failed the test.
- [x] Codex (`agent/codex/speed-insert-focus-test`, #24, #220) checks private
      Insert with focus reports at 1.199 and 1.200 seconds after a command.
      The test median / p95 fell from 1.30 / 1.37 s to 0.04 / 0.05 s across
      20 runs per version. The production safety delay remains 1.2 seconds.
- [x] Codex (`agent/codex/speed-client-retry-test`, #24, #210) checks the
      scheduled retry directly and waits for both client processes to exit.
      Over 20 runs per version the test median / p95 fell from 4.99 / 5.04 s
      to 0.465 / 0.51 s. Production timers are unchanged.
- [x] Codex (`agent/codex/speed-volume-target-es`, #24, #208) handles explicit
      Spanish volume percentages with no planner calls in 300 Linux dry runs.
      For “Pon el volumen a 30%.” the median / p95 fell from 1.890 / 4.409 ms
      to 1.285 / 3.420 ms. All three medians fell, but two p95s rose.
      See #208 for timings against a fake planner and the offline command.
- [x] Codex (`agent/codex/speed-stage-tests`, #24, #202) reduced the four
      stage connection tests from 4.326/4.347 s median/p95 to 0.349/0.376 s
      in 20 offline runs per version. The tests wait for real connection attempts
      and shorten only the test retry delay. Failed sockets close explicitly.
- [x] Codex (`agent/codex/speed-brave-es`, #24, #179) routed three Spanish
      Brave requests locally with the wrapped Snap launcher from #168. In
      100 Linux dry runs per phrase, planner calls fell from 300 to zero.
      “Abre Brave.” median/p95 to first command fell from 1.96/3.68 ms to
      1.27/3.06 ms with a fake provider in the cloud. The client advertises
      `open.brave_snap` alongside `open.app_only` for this shortcut.
- [x] Codex (`agent/codex/speed-spoken-stop`, #24) recognises “Cachivache,
      stop” and “Oye Cachivache, para” before planning. “Cachivache, stop Freefall” also
      pauses because both names address the assistant. All 300 Linux dry
      runs paused without a planner call. For “Cachivache, stop”, audio end
      to `Paused` took 0.50 ms median and 1.15 ms p95. Previously, audio end
      to the first `computer.commands` took 1.96 and 4.51 ms with a fake
      planner. “Cachivache, stop the timer” remains a task.
- [x] Codex (`agent/codex/speed-per-cent`, #24) added British English
      volume percentages. “Set the volume to thirty per cent” reached the
      Linux dry-run client in 1.41 ms median and 2.39 ms p95, down from
      1.46 and 4.23 ms with a fake planner (100 runs each). All 300
      requests across three phrases skipped the planner.
- [x] Codex (`agent/codex/speed-absolute-volume`, #24) added “pon el volumen
      a un 30%” and “establece el volumen al 30%”. All 300 dry runs skipped
      the planner. The first phrase reached the client in 1.27 ms median
      and 2.56 ms p95, down from 1.70 and 3.88 ms with a local fake planner
      (100 runs each, no simulated model delay).
- [x] Codex (`agent/codex/speed-device-spelling`, #24) preserved apostrophes
      in Bluetooth aliases. All 100 curly-apostrophe dry runs sent the requested
      name, up from zero. “Connect to Jo’s Headphones” took 1.24 ms median
      and 2.79 ms p95, previously 1.16 and 2.60 ms (50 runs per version).
- [x] Codex (`agent/codex/speed-polite-bluetooth`, #24) accepts one “por favor”
      before or after an explicit Spanish Bluetooth audio request. All 300 polite
      Linux dry runs skipped the planner. For “Por favor, conecta mis auriculares
      Bluetooth”, median / p95 dispatch was 1.62 / 3.62 ms, previously 1.67 / 2.60 ms
      with a fake planner (100 runs each). Local timings varied in both directions.
      These runs measure calls avoided and exclude hosted model latency.
- [x] Codex (`agent/codex/speed-polite-open`, #104, #24) accepts “por favor”
      before “abre” for the six apps in #85. In 100 measured Linux dry runs
      each for Spotify, Firefox and Google Chrome, all 300 requests skipped
      the planner. “Por favor, abre Spotify” reached the client in 1.33 ms
      median and 3.35 ms p95, down from 2.52 and 5.53 ms. The fake planner
      had no added delay. Live requests also skip a provider round trip.
      Guide, older clients and mismatched Private targets keep the planner.
      Full-screen clients advertising `open.desktop_id` also support
      choices like “abre Firefox (org.mozilla.firefox.desktop)”. The Linux
      launcher checks the exact ID among matching apps and excludes folders.
      Other installations can be selected from the system application menu.
- [x] Codex (`agent/codex/speed-realtime-usage`, #24) preserved the reported
      input and output token totals for the single-turn `openai-realtime` planner.
      The opt-in turn log captured both totals in 5,000 of 5,000 synthetic replies,
      up from zero. Median / p95 adapter and timing overhead was 30.05 / 142.64 µs
      versus 29.50 / 143.68 µs before. The test used a fake WebSocket without TLS.
      Live usage, pricing and accuracy remain unmeasured.
- [x] Codex (`agent/codex/speed-polite-volume`, #24) added “por favor” before
      or after a Spanish volume command. “Por favor, baja el volumen” reached
      the Linux dry-run client in 1.31 ms median and 2.69 ms p95, down from
      2.22 and 4.22 ms with a fake planner (100 runs each). All 300 polite
      requests skipped the planner. Guide still explains them.
- [x] Codex (`agent/codex/speed-element-text`, #24) skips per-character cleanup
      for printable accessibility text. With 150 synthetic English and Spanish
      controls, cleanup took 0.21 ms median and 0.41 ms p95, down from 2.51
      and 3.99 ms. Parsing the entire table took 0.48 and 0.86 ms, down from
      2.97 and 4.58 ms (200 runs per version). All parsed fields, planner
      lines and decision text matched. This measures new tables only.
- [x] Codex (`agent/codex/speed-vad-copies`, #24) skips unused copies of
      the growing voice buffer. With 19 s of synthetic speech and a partial
      transcript every second, cumulative audio copies fell from 457.69 MB
      to 10.17 MB. Processing the unpaced stream took 50.50 ms median and
      104.20 ms p95, down from 84.20 and 129.31 ms over 100 runs per version.
      Transcriber inputs and event times matched on a simulated clock.
      These timings exclude real speech recognition and device latency.
- [x] Port `freefall bench live` to Linux (WAV from a file or a Linux TTS instead of `say`,
      AT-SPI instead of AX) so we have one end to end number per stage. Done in #41.
- [x] A per-turn timing log in the brain: STT, planner, model call (with tokens in and out),
      decision, ack. Done in #44 (opt-in).
      Codex (#81, #24) skips the second context render and reply buffer when logging
      is off. With 150 synthetic controls, rendering took 12.69 µs median and 14.54 µs
      p95, down from 19.90 and 53.15 µs over 100 dry turns per version. The model
      received identical messages. See #81 for the script and the empty-screen case.
- [ ] Widen the instant grammar to the stage 2 commands (open, volume, Bluetooth, Wi-Fi) so
      common requests never wait for a model. Target: under 50 ms from text to command line.
      Codex (`agent/codex/speed-instant-network`, #24) checked the boundary between
      Bluetooth and network requests. “Wi Fi”, “hot spot” and network words separated by
      punctuation in names such as “Home-WiFi” and “office_VPN” stay with the planner (#47).
      A Bluetooth device that uses a whole network word in its name also goes to the planner.
      Codex (`agent/codex/speed-spoken-volume`, #67) added English percentages from
      zero to one hundred. “Set volume to thirty percent” reached the dry-run client in
      1.13 ms median and 1.91 ms p95, down from 1.95 and 4.36 ms with the fake planner
      (100 runs each). Number words require “percent” or “per cent” so “volume one”
      stays with the planner.
      Codex (`agent/codex/speed-spanish-volume`, #24) added Spanish percentages.
      “Pon el volumen al treinta y cinco por ciento” reached the Linux dry-run client in
      1.53 ms median and 3.93 ms p95, down from 2.55 and 6.13 ms with the fake planner
      (100 runs each). Relative amounts and requests with a second action use the planner.
      Codex (`agent/codex/speed-spanish-audio`, #24) added “sube el volumen”,
      “baja el volumen”, “silencia el sonido” and “activa el sonido”. All 400 Linux dry
      runs skipped the planner. “Baja el volumen” took 1.17 ms median and 3.53 ms p95,
      down from 2.08 and 5.30 ms with the fake planner (100 runs each). In Guide, the
      planner explains these four requests without changing the audio.
      Codex (`agent/codex/speed-spanish-bluetooth`, #24) added “conecta mis auriculares
      Bluetooth” and “desconecta el altavoz por Bluetooth”. Both require an explicit
      Bluetooth request. In 100 Linux dry runs each, the first took 1.27 ms median and
      3.25 ms p95 (from 2.26 and 6.23 ms with a fake planner), the second 1.28 and
      3.90 ms (from 2.20 and 5.94 ms). Guide still uses the planner.
      Codex (#85, #24) added “abre” with Spotify, Firefox, Google Chrome, Chromium,
      Thunderbird or VLC on Linux clients advertising `open.app_only`. This flag
      excludes folders. Full-screen app-only lookups recognize main Snap IDs such as
      `chromium_chromium` and refuse ambiguous installations. Firefox falls
      back to the exact `firefox-esr` ID if no match exists. Private mode
      keeps its normal app lookup without either fallback. Older clients,
      Private aliases, Guide, questions and extra steps keep the planner route.
      The first three apps skipped the planner in 300 dry runs. “Abre Spotify”
      reached the client in 1.94 ms median and 7.90 ms p95, compared with 2.03
      and 7.64 ms with a fake planner (100 runs each, no simulated model delay).
      Volume done: "set volume to 30", "louder", "mute" go from text to a checked line in
      7.7 us median, 10 us p95 (6,000 runs, cloud container). Open, Bluetooth (#51, #61)
      and output selection (#60) are instant too, and Wi-Fi now has a typed `wifi` line and
      instant phrases.
- [ ] Cut the tokens per planning step (prompt size, element tables instead of full frames
      where possible), with the accuracy suite showing no loss.
      #53 removed the repeated active task title. #64 skips a lone transcript identical
      to the task. See [planner text tokens](#planner-text-tokens) for the offline comparison.
      Live accuracy and provider usage remain open.
- [x] Make `make test-brain` faster. Codex (`agent/codex/speed-tests`, #24) shortened
      the HTTP fixtures’ shutdown poll and the static screen fixture’s wait for changes.
      The same 1,811 tests passed with 35 skips in 81.81 s, down from 167.69 s on cloud Linux
      (one full run each). Across 25 update tests the median teardown fell from 500 to 9 ms.
      The production wait for an app to respond stays at 1.5 s.

**Claude (client side):**
- [x] A timing line per command in the Linux client: capture, encode, send, act (#27; capture
      backend and frame size once per session in #38).
- [x] Capture and encode: one-pass frame pipeline and SIMD JPEG, 4.4x per frame (#29); JPEG
      strips (#37); an unchanged frame reuses its JPEG, idle grab 3.4 → 2.7 ms median (#59).
- [x] AT-SPI tree reads: calls in flight together, 5.4x (#32). Depth limits and target-only
      reads are not measured separately yet.
- [x] `open`: index the desktop entries once and refresh on change (#26, #30).

## Done when

- [ ] Each item above has a merged PR with before and after numbers.
- [ ] `project/MACHINE.md` has a speed baseline from the ThinkPad and the latest numbers.

## Linux instant command benchmark

Codex is checking explicit English volume targets for #24 on
`agent/codex/speed-volume-target` with a fake planner and the dry-run gate.

After `make venv`, run `.venv/bin/python tests/test_instant_bench.py` (#24).
It times five requests for app launch, volume, audio output, Bluetooth and Wi-Fi
from sending text to receiving the first checked command on a local WebSocket.
Each request alternates between a named fake planner and normal routing, with
five warm-ups and 100 measured runs per route. The script reports the median
and nearest-rank p95 in milliseconds.

Both routes use synthetic frames and the real safety gate in dry-run mode.
The scripted planner and fake decider add no simulated delay. Each sample
requires an explicit `allow` for the same command ID, the expected line and
mode, and the right planner call count (one planned, zero instant). The Spanish app
request also checks the instant command's app-only flag. Pytest runs one pair
per request without timing limits. These checks measure local dispatch only.
They exclude speech, model latency, model accuracy and device actions.

## Wi-Fi dry runs

Codex measured #66 at `0c53437` for #24 on `agent/codex/speed-wifi-baseline`.
Both paths used the same Linux WebSocket test client and the same safety gate from #66.
Only the session's initial matcher changed. With the previous matcher from `ba35db1`,
the fake planner returned the expected Wi-Fi line with no simulated delay. The instant
path delivered the same lines and skipped all 400 planner calls.

Times run from sending text to receiving the first command in dry-run mode, in ms
(median / nearest-rank p95). Each row alternated paths on the cloud machine for
100 measurements per path after five warmups each. This excludes network activation,
speech recognition and real provider latency.

| Request | Previous matcher + fake planner | Instant |
| --- | ---: | ---: |
| Turn on Wi-Fi | 2.41 / 6.21 | 1.46 / 3.42 |
| Turn off the Wi-Fi | 2.26 / 5.21 | 1.45 / 2.60 |
| Disconnect from Wi-Fi | 2.22 / 4.91 | 1.29 / 2.86 |
| Connect to Wi-Fi Office | 2.05 / 4.51 | 1.25 / 2.26 |

## App session turn timings

Run `freefall serve --runs-dir <private-directory>` to enable local JSONL logging.
Keep the directory private. Existing events can contain typed text.

Use `freefall replay --turn-stats <file.jsonl>` to print a JSON summary without
paths, task IDs, commands or replies. A directory selects the latest JSONL file.
The command reads the file locally. It exits unsuccessfully without a partial
report if the file is missing, unreadable, malformed or has no turn records.
Each `turn_timing` record must have a boolean `instant` field to identify its group.

The planner and instant groups each show a turn count. Each metric gives the
number of valid samples (`n`), median and nearest-rank p95. Missing or invalid
measurements are excluded. Zero counts. Token sums cover reported values only
and are null when none were reported. Compare `n` with the planner turn count
before interpreting a sum. These records do not establish task accuracy.

Codex (`agent/codex/speed-turn-stats`, #24) compared streaming with loading the
same 500-turn synthetic log before summarizing. Over 30 runs per method, median
and p95 peak Python allocations fell from 4,005.66 KiB to 73.41 KiB for both.
Median / p95 elapsed time was 14.46 / 21.71 ms versus 14.43 / 27.41 ms before.
Both methods returned identical statistics.

Each planner turn or instant dispatch records the task ID, turn number and these fields.

- `stt_ms` measures transcription on the first turn of a spoken task.
- `turn_ms` spans planner preparation through dispatch, or just dispatch for instant
  commands. It excludes transcription and waiting for the first frame.
- `planner_ms` measures preparation up to the provider request. `model_ms` follows the
  provider's stream clock through completion. `input_tokens` and `output_tokens` come
  from provider usage. Missing measurements are null. Instant commands skip the model.
- `decisions` and `decision_ms` count and sum completed automatic safety assessments.
  Time waiting for user confirmation is excluded from this sum.
- `acks` and `ack_ms` count and sum waits for command replies, including negative replies.
  Canceled requests and timeouts without a reply do not count.

Stages can overlap during streaming and concurrent assessment. Use `turn_ms` for elapsed
time instead of adding the stage durations.

## Planner text tokens

Codex measured #53 and #64 for #24 on `agent/codex/speed-token-baseline`. Across 30
single-utterance requests, the median user message fell from 167 to 135 tokens with
`o200k_base`. The Linux test fixture used the CLI default drawing instructions, a three-turn
limit and no accessibility table. The system message added 860 tokens in every case.
For this fixture, the median for both messages fell from 1,027 to 995 (3.1%).

Each cell gives the median and nearest-rank p95 for the user message alone.

| Input | Before #53 | After #53 | After #64 |
| --- | ---: | ---: | ---: |
| Typed request | 148 / 158 | 135 / 140 | 135 / 140 |
| Single spoken request | 167 / 182 | 154 / 164 | 135 / 140 |
| Spoken request with a correction | 175 / 190 | 162 / 172 | 162 / 172 |
| Active task differs from the request | 138 / 143 | 138 / 143 | 138 / 143 |

The second tokenizer, `cl100k_base`, gave 169.5 / 192, 156 / 171 and 136.5 / 144
for the single spoken request. Both tokenizers came from `js-tiktoken@1.0.21`
in a temporary benchmark directory. The app has no new dependency.

The offline dry runs used 15 English and 15 Spanish requests per row, one queued task,
a fixed synthetic frame and a fake provider. The comparison checked the exact text sent
to the provider on both sides of each change. Only duplicate lines or titles disappeared.
All corrections, queued titles and switched task titles stayed intact. The script and
revisions are in [#70](https://github.com/sergiopesch/cachivache/pull/70). These counts exclude images and chat formatting.
They measure prompt size. They cannot establish billed usage or live model accuracy.
