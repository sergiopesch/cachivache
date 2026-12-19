# Freefall protocol

`freefall-protocol.v1.json` is the client-brain wire contract as JSON Schema
(draft 2020-12). One WebSocket per session at `ws://127.0.0.1:8765/v1/session`.
Each text frame is one JSON envelope `{type, id, session, ts, data}` and
validates against the schema; binary frames carry media with a 13-byte header
(`x-media`).

## What the file holds

- `$defs/Envelope`: the envelope, the list of event types, and which `data`
  schema each type uses. Brain frames always carry `id`, `session` and `ts`.
- One `$defs` entry per payload, with `x-events` (the event names that use it),
  `x-direction` (`client-to-brain` or `brain-to-client`), `x-swift` (the
  Swift type) and `examples`.
- `x-media`, `x-modes` (`dry-run` is the default), `x-capabilities`,
  `x-client-errors` and `x-observed-via`: the enumerations clients share.
- `x-draw`: drawing on screen (shapes, ink, the answer card): the lines, options,
  limits and user controls. The macOS client implements it; Windows and Linux
  are marked TODO there and do not send the `draw` capability yet.

Unknown fields are rejected (`additionalProperties: false`), so a field added
on one side and not here fails the tests.

## Who checks it

| Implementation | Test |
|---|---|
| Python brain | `tests/test_protocol_spec.py`: the events the brain receives and emits match the spec, emitted keyword fields are known, every frame of a fake dry-run session validates, the media header and modes match |
| Swift client | `tests/test_protocol_spec.py` reads `Protocol.swift` (events, fields, JSON types, what may be null); `ProtocolSpecTests.swift` decodes every example into the Swift types |
| Rust clients | `clients/core/tests/spec.rs`: events, media header, modes, client payload keys, brain examples parse |

`make test-protocol` runs all three.

## Changing the protocol

1. Edit the schema first, with an example for any new payload.
2. Update the brain, the Swift client and `clients/core/src/protocol.rs`.
3. `make test-protocol`. A new optional field keeps v1; removing or renaming a
   field, or changing what a field means, needs v2 at a new path.

## Rules every client keeps

- Dry-run is the default mode: plan every event, post nothing.
- Push to talk uses `audio_in` frames followed by `input.audio.end`. If Stop
  interrupts a recording, the brain discards its remaining frames through
  that end marker. A client keeping the connection open must still send
  the marker before another recording or a switch to Live. A client
  closing the connection can simply disconnect.
- Hands-free speculation: at a pause inside an utterance and while the voice
  detector's hangover runs, a client may send the utterance so far in a
  short session of its own, ending with `input.audio.peek`. The brain starts
  transcribing it and keeps the pending transcript, in memory, for at most
  10 s. The request's `input.audio.end` may then carry `peeked`, the byte
  length of that peek, when no speech followed it; the brain reuses the
  transcript only if the request's first `peeked` bytes are the same audio.
  Nothing is planned, run or shown from a peek.
- Lookups ahead (Sergio's choice, 17 Dec 2026): when the words of a peek
  hold a request, the brain may start that request's lookups before he
  finishes speaking: the Spotify search, the web search, and the answer
  model's routing call. The words so far therefore go to those services
  even if he then takes them back or keeps talking; a result for words he
  withdrew is dropped unused. This happens only when the peek's own
  `session.create` carries `lookups.ahead`. A peek's session is always
  dry-run and full screen, so the brain cannot see from it that the
  listening client is in Guide or in a Private capture: such a client must
  leave `lookups.ahead` (and `media.mpris`) out, as must a client whose
  Stop would not reach the brain while nothing runs (no standby session
  connected at that moment), and its peek is then
  transcribed and nothing else. A client that sends no `lookups.ahead`
  gets no early lookup at all. With it, the request's own checks apply on
  the peek's session: the answer model and web search only with
  `answers.disclosed`, Spotify only with `media.mpris`. Nothing starts in
  Guide, in a Private capture, during Live, for a stop or a bare pause, for
  a shop search, or for the planner. A lookup's result is kept in memory
  for at most 20 s (at most 8 at a time), apart from the 10 s transcript,
  and is used only by a request with the same words. A Stop cancels the
  lookups not yet used, and a peek whose session opened before a Stop starts
  none. The brain also checks for itself that a standby session is
  connected when the words come in, and the end of a standby session counts
  as a Stop.
- Closing early: when a peek's `session.create` carries
  `speech.close_early` and its words are one complete instant command of a
  kind that is whole as soon as it is heard (pause, next, previous, mute, a
  volume level, or an up or down that says how much, or a bare stop; not a
  bare "turn the volume down", which often goes on "to twenty percent",
  nor a bare "play"), the brain answers on that same session with
  `input.audio.complete` and the peek's byte length. The words must be a
  statement ending in a full stop or "!", with the one request as its
  last words and nothing withdrawn or added after it. Never for anything
  asked (a transcript ending in "?"), a music search ("Play some jazz."
  often goes on), dictation, opening an app, or anything a model would
  take. The client may then close the utterance early instead of waiting
  out its pause, but only for that very peek (a client keeps its own
  serial number for each peek; an equal length is not the same peek, and
  an answer for another session is ignored), only if it has heard no
  speech since, with audio already read heard first, and not before its
  own bound of quiet (the Linux listener: 300 ms; its pause is 450 ms).
  The request follows as usual with `peeked` and is decided again from
  its own audio. Nothing is run, shown or sent anywhere from the
  answer itself, and a client that gets none closes at its usual pause.
- Live uses continuous `audio_in` between Live start and stop. It needs
  no `input.audio.end`. When the brain ends Live (including double Esc)
  or startup fails,
  audio may already be queued behind Stop. The brain discards it until
  the client stops its mic and sends `live.stop` or starts a fresh stream
  with `live.start`. Before switching back to push to talk, send `live.stop`
  on the same socket after the last Live frame. Without that acknowledgement
  the first `input.audio.end` discards the ambiguous recording, asks for
  a repeat and resets the stream. Reconnecting also starts clean.
- Compatibility with `Freefall.app/0.2` only. This client flushes its mic
  on `live.state` off but sends no `live.stop` in response. The brain follows
  off with a single dry-run `wait 0`. The matching result (including refusal
  after Esc) shows that the client processed off. Audio before that reply
  stays discarded. A new Live session invalidates any outstanding reply.
- Guide mode never acts: the client itself refuses every input-posting line
  (click, press, type, element lines) in a guide session, whatever the brain sends.
- `session.create.platform` (`macos`, `windows`, `linux`; absent: the brain
  assumes its own OS) tells the brain which keyboard to plan for: ctrl
  shortcuts on Windows and Linux, where `cmd` is the Windows or Super key.
- Full-screen capture is the default; Private mode binds to one app instance
  (pid plus start time) and fails closed (no window, no frame; a foreign frame
  or a reused pid stops capture for good).
- A Linux client advertising `open.app_only` accepts `app_only: true` on an
  `open` command to exclude folders from name resolution. Private mode still
  requires the bound target and keeps its normal app lookup even with this
  flag. Only full-screen app-only commands can use additional package aliases.
  Brains omit this field unless advertised and leave app-only requests with
  the planner on older clients.
- A client advertising `speech.hands_free` heard the request while listening
  all the time: speech that held no request is ignored quietly, so the brain
  sends the `unclear` error as before and shows no card for it. Other refusals
  and failures go to the stage as a notice card when one is connected, and
  only then no `error` event is sent.
- A client advertising `capture.after_ts` puts `after_brain_ts` in
  `media.frame.meta`: the newest brain event `ts` it had received before the
  frame's pixels were acquired: the grab's start, or for a buffered stream
  frame (a PipeWire buffer on Wayland) the compositor's own production
  timestamp (`spa_meta_header.pts`, CLOCK_MONOTONIC), never when the buffer
  was delivered or copied. A buffer without a trustworthy timestamp carries no
  `after_brain_ts`. cachivache uses it as an acquisition boundary: after the
  stage window confirmed it hid its cards, the planner takes only frames whose
  grab started after a brain event sent past that point. Without the
  capability, a session refuses hosted capture while the stage is enabled.
  On a static screen no new stream buffer may arrive after the boundary; the
  capture is then refused after 5 s rather than using an older buffer.
- A full-screen Linux client advertising both `open.app_only` and
  `open.brave_snap` recognises the wrapped `brave_brave.desktop` entry for
  app-only opens of Brave. The Spanish shortcut stays with the planner if
  either capability is missing. Gio advertises the alias only if the Snap
  entry is visible at session start. Native-only installations stay with
  the planner. Private lookup is unchanged.
- A full-screen Linux client advertising `open.url` accepts
  `open "https://…"`: a plain https address (host with a dot, no user
  info, port or spaces, at most 200 characters) handed to the default
  browser, which shows it in the window that is already open. The brain
  sends only addresses from its own list of named sites (never one a
  model or the speaker wrote). A session bound to one app never
  advertises it and refuses such a line.
  `open.url_brave` adds that the default handler for https is Brave
  (`gio mime x-scheme-handler/https` at session start): only then does a
  request that names Brave use the shortcut.
- `quit.app`: the client runs `quit "App"`: it asks the running app with
  that name (an installed app, never a folder) to quit, all of its
  windows, with a polite request the app may answer with its own prompt
  about unsaved work; it never forces it. Full-screen sessions only. The
  brain sends the line only for a spoken request that names the app,
  never because a model wrote it.
- `minimise.app`: the client runs `minimise "App"`: it minimises the shown
  windows of the running app with that name (an installed app, never a
  folder), found by the app's processes (a window that gives no pid: by
  its window class). Nothing is closed. Only windows the client can ask the window manager about
  (X11 windows, so XWayland apps on GNOME) are minimised; an app with none
  is an error. Full-screen sessions only. The brain sends the line only for
  a spoken request, never because a model wrote it.
- `decides.disclosed`: the client tells the user which services
  `session.created` `decides` names. With the decision step on
  (`decide_tools`), the brain sends a whole spoken utterance (text only)
  to those services only for a client that advertises this.
- A full-screen Linux client may also advertise `open.desktop_id` alongside
  `open.app_only`. With both capabilities, the brain can offer an explicit
  choice after an ambiguous lookup and send `open "Firefox (firefox.desktop)"`
  with `app_only: true`. The launcher filters matches for Firefox by the exact,
  case-sensitive desktop ID `firefox`. An absent ID fails without fallback.
  Ordinary opens and Private capture never use this syntax.
  For an ambiguous app-only lookup, the command result's `error` is
  `ambiguous_app: ` followed by a JSON array of desktop IDs without the
  final `.desktop` suffix, for example `["Firefox, ESR","org.mozilla.firefox"]`.
  Each string is one complete ID. The brain offers only IDs that its command
  grammar accepts and suggests the system menu for unsupported IDs or a
  malformed reply. It never retries automatically.
- Accessibility reads only the bound target. Secure text fields and everything
  under them are never read or listed. Another app's name never goes to the
  brain (`client.state.frontmost_app` is the target's name or null).
- Esc twice stops everything (`computer.input.nack` with scope `escape`). A client
  that draws clears its drawings on one Esc and says so (`draw.event` cleared).
- Drawings never post input and are never drawn over a password field.
- A client without UI denies every `confirm.request`.
- The brain listens on loopback only unless the user opts into a remote brain.

## Stage contract (cachivache)

`stage.v1.json` is a separate contract between the brain and cachivache's stage
window (ADR 0004 in `project/decisions/`). It is not part of `/v1/session` and no
upstream client reads it.

- Transport: newline-delimited JSON on the owner-only Unix socket
  `~/.freefall/stage-<port>.sock` (the `/v1/stage` endpoint). The brain checks the
  peer's user id (`SO_PEERCRED`) and refuses anything but this user.
- The stage's first line is `hello` with the per-launch token the desktop app
  wrote to a 0600 file and passed to the brain as `FREEFALL_STAGE_TOKEN_FILE`.
  Without that file the brain serves no stage at all.
- A `/v1/session` client publishes cards only if its WebSocket handshake carried
  the same token in `X-Cachivache-Launch`; the session schema is unchanged.
- Cards carry a kind plus data, never HTML or pixels. Actions come back as
  `card_action` and are accepted only for a live card and an action it offered.
- Masking (ADR 0003): before the planner captures the screen the brain sends
  `mask` with a sequence number. The stage hides its window, removes every card
  from the page (and so from the accessibility tree), then answers `masked` with
  the same number. Until every connected stage has answered, capture stays off;
  a stage that does not answer in time is dropped and that capture is refused.
  While masked no card is sent or replayed; live cards stay in the brain and
  are sent again when the capture ends. Only frames taken after the answer
  are used. Live holds the mask for as long as it streams the screen. A stage
  dropped without confirming blocks every capture until a stage confirms a
  mask. Answers (card or notification) wait for captures to end, and a
  capture waits for an answer that is already going up.
- A `products` card's `data.items[]` may each carry `thumb`: a
  `data:image/jpeg;base64,…` URL the brain made (the shop's first picture,
  fetched from a closed list of image hosts, re-encoded, at most 240 px a
  side and 16 KiB; at most 12 on a card). It is the only picture an item may
  show; `image` is the shop's URL as inert data and is never loaded by the
  stage. Thumbnails arrive as one refresh of the ready card (or with the
  items when fetched before), so an item without `thumb` needs a placeholder.
- A `volume` line's `observed` result may carry `before` and `after`
  (`{"percent": 0-150, "muted": bool}`, read with `wpctl get-volume` around the
  change). The brain then shows a `system` card (from -> to) with Undo, which
  sends the lines that restore `before` through the same gate and client path.
  Without both levels there is no card. A `before` above 100% gets no Undo
  (lines never set more than 100%).
- A `volume output` result may carry `from` and `to` (the full `wpctl` output
  names, only when the default changed): the card's Undo sends
  `volume output "<from>"`. A `bluetooth` result with `via` `bluez-connect` or
  `bluez-disconnect` carries `device`, the alias of the device it changed: the
  card names it and Undo sends the opposite line for that exact alias, never
  the user's words ("headphones"). These two Undos go out with `exact: true`
  and only to clients advertising `system.exact`, which then match the alias
  or output name exactly (no kind, word, case or partial fallback, so a
  similar device left after the original went away is never changed). Cards
  from a client without it show the change with no Undo.
- Undo belongs to the card, not the session that published it. When clicked,
  the hub runs it on the newest live client session of this launch that acts
  (Linux, not dry-run, idle), as that session's job: Stop cancels it. System
  lines need no screen frame, so a client standing by between requests can run
  it: a `session.create` with `standby: true` (capture-free, refuses every
  event but command results, nacks, confirm replies and client state) is
  preferred. No such client: `rejected` `no_client` (or `busy`), and Undo stays
  offered. An Undo that is refused, fails or is stopped is offered again and
  every stage gets `rejected` `failed`.
- One `answer` and one `system` card at a time: publishing a new one sends
  `dismiss` for the previous one of that kind first, so answers do not pile up or all come back after a capture.
- Tests: `tests/test_stage.py` (schema examples, auth, routing, rejections, masking).
