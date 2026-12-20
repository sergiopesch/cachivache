# Results placement inside GNOME Shell

[ADR 0005](../../../../project/decisions/0005-quiet-results.md) describes
the proposed extension. This directory contains the placement calculation,
a read-only workspace adapter, a check for the shared GTK window and
an offline paint guard. Only the isolated tests connect the guard.
The desktop installer leaves it out. GTK still lets GNOME decide
placement and focus.

## Identifying the shared window

Use `matchesResultsWindow(Meta, window, peer)` only inside Shell, once
the running app and its request have been authenticated. Compare a native
Wayland toplevel with these independent observations.

- `sender` is the unique bus name of the caller. Resolve the current
  `owner` of `io.github.sergiopesch.Cachivache` and the sender's Unix
  `pid` through the bus. Never accept those values from the payload.
- `statusId` is the GTK application window ID of the shared status
  view, bound to that launch by the trusted app. Never take a window
  selector from a model or use a title to choose between windows.
  The hidden renderer can have the same process and application ID.
- A failed match cannot be used as a new-window request. Keep the view
  hidden. Use the same verified object for rechecks, recheck ownership
  and cancel on disconnect, ownership change or window destruction.

The comparison alone cannot authenticate the app or authorize display.
A bus name can be claimed by another program. The trusted launch binding,
owner monitoring and control of the first frame are still required.

## Headless Wayland check

`clients/linux/desktop/tests/wayland_target.mjs` uses Shell's automation
runner. It creates two synthetic GTK windows on the same connection and
checks the bus credentials against the launched process. It reports when
the shared view can be identified and whether showing it changes focus.
Before requesting a reveal, it sets, repeats and clears a background
result. It checks both tray icon names over D-Bus and fails on any extra
app window map or focus change during these updates. This checks the
exported state. The headless session has no AppIndicator host.
**A passing identity check can still report a focus transfer.**

In 20 headless runs with Mutter 48.7, the shared view failed the
comparison at `window-created` and matched at `map`. Its actor was already
mapped, and the view took focus from the other window by its first frame
even without a call to `present()`. Matching and then moving the view
at map time cannot guarantee a quiet reveal. Keep the integration
disconnected. The existing tray can signal available results without
mapping a window. The same focus transfer occurred in 20/20 headless
Mutter 50.2 runs, ten at each size below. The synthetic Shell label
kept focus on the other window in the separate surface check.

The second part switches from status to a synthetic result in the
already mapped GTK window. Only the test arranges its own two windows.
It gives focus to the other one and rechecks the bounds before each
Shell paint during the switch. A new map, focus
change or invalid position fails the check. The test then moves the
other window over the result and back. At `paint-view` it compares
both buffer rectangles independently. The results actor must already
have zero paint opacity on the first overlapping paint and stay masked
when space opens up again. At the centre of the window the test asks
Clutter which actor would receive a pointer event, without sending
one. It must pick the result before overlap and exclude it once
the other window moves away.

The same GTK window handles successive requests. Leaving the results
page revokes the original ID. On the status page GTK issues a fresh
pending ID over the private pipe before switching pages. A second
preparation replaces the first. Shell installs the new guard, then
replays the obsolete switch. Only the newest ID may switch pages,
and only once. If the window is too tall, Shell cancels the request
and checks that GTK refuses the cancelled switch.

The fixture separates three events on the same one-use request.

1. GTK switches to Results. The stack child mapped synchronously
   in these runs. A hidden actor may never get another frame, so the
   switch reply does not depend on a GTK paint.
2. Shell rechecks the plan and sends the answer. GTK acknowledges
   submission immediately, even when WebKit has yet to render the card.
3. After a Shell paint with the guard still valid, Shell confirms the
   placement. GTK rejects early, duplicate, superseded and retired
   confirmations. WebKit can report a previous heading as soon as GTK
   switches pages, even if Shell has already masked the window. From
   the start of the switch the fixture holds one observation per live
   result. It counts a result as read only after both confirmation
   and a matching heading observation. Unmapping drops the observations.

In all four cancellation tests, withdrawal must remove the actor from
pointer picking and keep it unmapped through the next Shell paint.
The first three call the guard’s stop function directly. The first two
do so just after writing the command, before reading the reply, and
check another paint after the reply.
With the default empty page, expect the following outcomes.

- During the switch, the answer never reaches the label or WebKit.
  Only the next background answer is unread.
- During delivery, the answer reaches GTK but Shell withholds
  confirmation. The first answer and the next background answer both
  remain unread in WebKit. This withdraws the placement of a live
  result. Stopping a task or dismissing its card is a separate action.
- After WebKit reports every matching heading, GTK sends the request ID
  to Shell. Shell stops the guard before confirming placement. GTK
  checks that the observations are still held at withdrawal and drops
  them on retirement. Both answers stay unread. A late confirmation
  must fail.
- At that same point, a separate run moves the other window until its
  buffer overlaps Results by one logical pixel. Shell withholds
  confirmation and lets the guard detect the overlap. The first
  overlapping paint must already have an unmapped Results actor with
  zero opacity. The test checks the width on that paint and checks
  pointer picking at the unobstructed centre before moving the window
  back. Neither answer may be counted as read.

In the normal run, calling the old guard's stop function must leave
the result visible. GTK rejects withdrawals for the original view
and the superseded request, a missing ID and an ID with extra data.
Only the current guard can mask the actor on overlap. GTK consumes
its ID before hiding the window, so a duplicate is ignored.

After masking, Shell sends the withdrawal for the current request.
Closing the window would dismiss the results. GTK checks that the
view unmapped and the Results toggle reset. Shell independently waits
for the window's `unmanaged` signal and the actor's `destroy` signal.
The actor must stay unmapped until destruction. A background update
must leave the tray marked without another map or focus change.

Run only in an isolated, disposable cloud session with GNOME Shell, its
performance helper, GTK 4, libadwaita and system PyGObject. From the repo
root on a machine with those packages and Bubblewrap, use

```sh
bwrap --ro-bind / / --tmpfs /tmp --tmpfs /run --dev /dev --proc /proc \
  --unshare-net --unshare-pid --die-with-parent \
  env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run \
  GSETTINGS_BACKEND=memory GDK_BACKEND=wayland GSK_RENDERER=cairo \
  LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none XDG_SESSION_TYPE=wayland sh -es <<'SH'
mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR"
timeout -k 2 15 dbus-run-session -- sh -ec '
  export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
  case "$(gnome-shell --version)" in
    *" 48."*) set -- --sm-disable ;;
    *" 50."*|*" 50") set -- --force-animations ;;
    *) set -- ;;
  esac
  exec gnome-shell "$@" --headless --no-x11 --virtual-monitor=1366x768 \
    --wayland-display=cv-target-test \
    --automation-script="$PWD/clients/linux/desktop/tests/wayland_target.mjs"
' > /tmp/shell.log 2>&1 || { cat /tmp/shell.log; exit 1; }
cat /tmp/shell.log
if [ "${CACHIVACHE_TEST_SURFACE:-}" = 1 ]; then
  grep -q '^Layout Stop check passed' /tmp/shell.log
  grep -q '^Surface check passed' /tmp/shell.log
  if grep -q 'Spurious clutter_actor_allocate' /tmp/shell.log; then exit 1; fi
elif [ "${CACHIVACHE_TEST_SURFACE:-}" = tray-open ]; then
  grep -q '^Tray open passed' /tmp/shell.log
  if grep -Eq 'Script failed|CRITICAL|Traceback|JS ERROR' /tmp/shell.log; then exit 1; fi
elif [ "${CACHIVACHE_TEST_SURFACE:-}" = tray-timing ] || [ "${CACHIVACHE_TEST_SURFACE:-}" = tray-settled ]; then
  grep -q '^Tray timing passed' /tmp/shell.log
  if grep -Eq 'Script failed|CRITICAL|Traceback|JS ERROR' /tmp/shell.log; then exit 1; fi
elif [ "${CACHIVACHE_TEST_SURFACE:-}" = lifecycle ]; then
  grep -q '^Lifecycle check passed' /tmp/shell.log
  if grep -Eq 'Script failed|Spurious clutter_actor_allocate|CRITICAL' /tmp/shell.log; then exit 1; fi
fi
SH
```

Use the version-specific options only on this disposable display.
Shell 50.2 rejects `--sm-disable`. With software rendering, startup
sometimes finished before Shell connected its automation callback.
`--force-animations` kept startup active through the import here.
It changes the conditions for timings. Keep the original flags on 48.

Run again with `--virtual-monitor=1366x960`. Check both the target and
reuse verdicts. With Mutter 48.7 here the 480 × 680 GTK view had a
602 × 802 buffer including shadows. On the shorter display, reuse was
refused because the buffer exceeded the 736-pixel work area. On the
taller display, the in-place switch kept focus and bounds stable.

Mutter 50.2 with GTK 4.22.4 gave the same verdicts with a smaller
530 × 730 buffer. On the short display it began at y = 63, so its
bottom reached 793 while the work area ended at 768. A height check
alone would miss that overhang. Look for `Reuse refusal check passed`
on the short display. This also checks rejection of a stale retry.
Look for `Withdrawal check passed`, `Guard check passed`,
`Request check passed` and `Retirement check passed` on the taller
display. The default test
uses a label in the real status window. With WebKitGTK 6.0 installed,
repeat the taller run with
`CACHIVACHE_TEST_WEBKIT=1` beside `GDK_BACKEND=wayland` inside
`env -i`. That run embeds the real stage, sends a synthetic weather
answer and waits for the renderer to report a second, unread answer
after withdrawal. The first answer must remain available and read.
Only the new answer should count toward the unread badge.

Rerun at 1366 × 960 with one flag at a time inside `env -i`. The first
two work with either the label or WebKit. Check for
`Retirement check passed` on every run. On the software renderer here,
use `WEBKIT_DISABLE_DMABUF_RENDERER=1` for WebKit in that environment.

| Flag | Expected output |
| --- | --- |
| `CACHIVACHE_TEST_CANCEL_SWITCH=1` | `Cancellation check passed` |
| `CACHIVACHE_TEST_CANCEL_DELIVERY=1` | `Delivery check passed` |
| `CACHIVACHE_TEST_CANCEL_OBSERVED=1` (WebKit only) | `Observation check passed` |
| `CACHIVACHE_TEST_CANCEL_OVERLAP=1` (WebKit only) | `Overlap check passed` |

To test an existing answer, add `CACHIVACHE_TEST_POPULATED=1` to
the taller WebKit run. Repeat without cancellation and with each
cancellation flag separately. Look for `Population check passed`.
The first background answer must arrive behind the status page with
one unread result, a marked tray icon and no map or focus change.
The fixture then checks these counts after withdrawal and a final
background answer.

| Placement | Unread | Which answers remain unread |
| --- | --- | --- |
| Confirmed before overlap | 1 | Only the final answer. Both earlier headings were observed. |
| Cancelled during the switch | 2 | The previous and final answers. Delivery was skipped. |
| Cancelled during delivery | 3 | All three answers. Shell never confirmed the placement. |
| Stopped after heading observations | 3 | Both observed answers and the final answer. |
| Overlap before confirmation | 3 | Moving the other window back leaves all three unread. |

The fixture inspects actor state. It cannot certify the final pixels,
keyboard focus on a new map, input routing across the whole surface
or the fit of every WebKit card.

The test starts no voice services and uses neither an installed
extension nor a real user bus.
For the portable checks, run `node clients/linux/desktop/tests/target.mjs`
or use `gjs -m` in place of Node.

## Timing the tray update

Run the [headless command](#headless-wayland-check) at 1366 × 960
with WebKitGTK 6.0. Add these settings inside its `env -i` block.

```sh
  CACHIVACHE_TEST_SURFACE=tray-timing CACHIVACHE_TEST_WEBKIT=1 \
  WEBKIT_DISABLE_DMABUF_RENDERER=1 \
```

Look for `Tray timing first`, `Tray timing repeat` and `Tray timing passed`.
Each run uses a fresh app. Once WebKit has loaded, GTK delivers one
synthetic answer to the hidden stage. Before the repeat it dismisses
the card and waits for WebKit to report an empty page and for both
tray icon names to reset. Both answers must stay unread while present.
No new window may map or take focus.

GTK and Shell use the same monotonic clock. The first interval
(`to_shown_us`) starts when GTK submits the answer and ends at the
results callback for WebKit’s `shown` message. The second
(`from_shown_us`) ends when Shell has received both `NewIcon` and
`NewAttentionIcon` from that app’s StatusNotifierItem. The test
checks both icon names over D-Bus separately. The sum (`total_us`)
excludes startup, speech and the time taken by a panel to draw the
icon. This private session has no panel host.

To separate startup work from delivery, repeat the command with
`CACHIVACHE_TEST_SURFACE=tray-settled`. This control waits until at
least 350 ms after GTK receives the page’s loaded message. Both modes
report the elapsed time from that message to submission as `page_age_us`.
Shell checks that both answers use the same page and rejects an early
start in the control. The wait is outside `total_us`. Only the test
waits. Adding that wait to the app would delay the first answer.

### Opening the first unread answer

Use the same headless command with `CACHIVACHE_TEST_SURFACE=tray-open`
in place of `tray-timing`. Look for `Tray timing first`,
`Tray open to_painted_us=… to_first_frame_us=…` and `Tray open passed`.
After the quiet delivery and focus check, the GTK fixture sends
a DBusMenu click for **Show results (1)** on its private bus. Only
this request may map the shared window. The test uses a prebuilt
status window without a panel host or real input.

Both intervals start just before the click. One ends at the validated
`painted` reply from the same page, sent from the second WebKit animation
callback. The other ends at the matching Shell actor’s `first-frame` signal.
Neither measures when the card reaches the physical display.
The answer must remain available. The test also waits for its heading
to count as viewed, checks one Results map and requires fresh signals
and reset values for both tray icons. The heading may be observed
before or after the paint reply.

On 20 Dec 2026 we ran 20 pairs of fresh private GNOME 50.2 sessions
with software rendering at 1366 × 960. Alternate which runs first.
For the control use the app, stage and `wayland_target.py` from
`59152443` with the same updated Shell timer. Its direct method call
was a test shortcut. The old menu had no direct route to Results.
Values are median / nearest-rank p95 in ms.

| Open method | WebKit painted reply | Shell first frame |
| --- | ---: | ---: |
| Direct call | 34.94/43.93 | 30.79/36.07 |
| Show results via DBusMenu | 36.19/50.00 | 33.34/49.08 |

All 40 sessions passed. Ten sessions logged a closed bus at WebKit shutdown.
In a separate rapid reopen check, deliver a fresh synthetic answer,
click Show results, wait up to five seconds for the dot to clear,
then dismiss and immediately repeat in the same session. Before the
native mapping fix, 7/20 answers on GNOME 50.2 and 3/20 on 48.7
stayed unread. After the fix all 40 cleared. The host asks WebKit
to observe the current headings again. It never reuses a hidden
observation or confirms a provider from a heading.

In #898 the fixture called `show_window(results=True)` directly.
On 20 Dec 2026 we compared that stage with a disposable copy
that removed only `font-family: system-ui, sans-serif` from `body`
in `stage/stage.css`. Run 20 pairs of fresh sessions, alternating
which stylesheet goes first. Private GNOME 50.2, 1366 × 960,
software rendering, median/nearest-rank p95 in ms.

| Stage | Submission to shown | Submission to both tray signals | Open to painted |
| --- | ---: | ---: | ---: |
| Current | 13.03/17.88 | 13.94/20.59 | 31.81/44.43 |
| Without body font | 5.80/9.52 | 7.48/21.19 | 37.58/48.60 |

Keep the body font. The alternative delivered the hidden answer
sooner but took longer to open it. All 40 sessions passed.
Seven logged a closed bus at WebKit shutdown.

### First answer by page age

GNOME 50.2, software rendering, 20 Dec 2026. Run 20 pairs of fresh
sessions, one at a time, alternating which mode goes first. Page age
is the observed range in ms. Delivery intervals are median / nearest-rank
p95 in ms, computed separately for each column.

| Mode | Answer | Page age | To shown | Shown to both signals | Total | Total ≤ 16 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| tray-timing | First | 0.072–8.797 | 15.40 / 21.21 | 1.05 / 10.61 | 17.15 / 30.63 | 7/20 |
| tray-settled | First | 350.588–352.763 | 6.54 / 11.58 | 1.31 / 2.82 | 7.69 / 13.26 | 19/20 |
| tray-timing | Repeat | 225.388–254.105 | 2.03 / 4.99 | 1.51 / 2.71 | 3.52 / 6.94 | 20/20 |
| tray-settled | Repeat | 567.047–585.962 | 2.02 / 7.25 | 1.34 / 1.90 | 3.21 / 9.02 | 20/20 |

Most of the difference in first delivery came before `shown`. Even on
the older page the first card took longer than the repeat. All 40
sessions passed. Eight logged a closed bus at WebKit shutdown.

In 20 additional pairs, disposable copies of the test and stage
sent a marker on entry to `card()`. GTK measured from submission to
receipt of that marker. The page separately used `performance.now()`
to time entry through `restoreReadingPosition()`, reporting after
`shown`. All cards were hidden. These probes add work and are absent
from the table above and the app.

| First answer | GTK submission to marker receipt (ms) | Page handling (ms) |
| --- | ---: | ---: |
| tray-timing | 10.93 / 15.90 | 4 / 5 |
| tray-settled | 2.19 / 6.60 | 5 / 8 |

The larger change was in the marker round trip. It includes scheduling
and communication in both directions, so it cannot isolate the cost of
dispatch to WebKit. The two intervals can overlap. Do not add them.

### Earlier comparison across Shell versions

Cloud software rendering in #893, 20 sessions per version on 20 Dec 2026.
Run one session at a time and alternate which version goes first.
Times in ms are medians and nearest-rank p95s across the same 20
pairs for each version. Compute percentiles separately for each
column. Compare first and repeat within a version because GTK builds
and Shell animation settings differ.

| Shell | Answer | To shown | Shown to both signals | Total | Total ≤ 16 ms |
| --- | --- | ---: | ---: | ---: | ---: |
| 48.7 | First | 5.98 / 14.73 | 1.06 / 1.89 | 7.09 / 15.93 | 19/20 |
| 48.7 | Repeat | 1.96 / 3.17 | 1.27 / 1.78 | 3.13 / 4.82 | 20/20 |
| 50.2 | First | 15.31 / 21.27 | 1.03 / 17.42 | 16.77 / 39.83 | 8/20 |
| 50.2 | Repeat | 2.17 / 4.56 | 1.45 / 1.74 | 3.49 / 6.76 | 20/20 |

On 50.2 the first answer usually spent most of its time waiting for
`shown`. In two cases the interval after that callback alone exceeded
16 ms. All 40 sessions exited successfully. Nine logged a closed bus
when WebKit released its name at shutdown. In a separate command
check with the test suite running, a 50.2 repeat took 18.12 ms.
The isolated samples do not guarantee the same timing under load.

## Trying a fresh surface without a window

Run the headless command above with `CACHIVACHE_TEST_SURFACE=1`
inside `env -i`, at both 1366 × 768 and 1366 × 960. Use this flag
on its own. After the tray checks, this path skips the GTK results
window entirely. Look for `Layout Stop check passed`, `Stop check passed`,
`Refusal check passed`, `Restore check passed` and `Surface check passed`.
The command checks the log inside the disposable session because Shell
can exit successfully even if Clutter warned about a detached label.

The fixture maximizes its own GTK window and sends a reveal signal
over the private bus. Shell must read the result and refuse placement.
After restoring the window, the fixture checks that the same label
fits and the original deadline has yet to pass. Repeating the signal
must fail before a second read. Only a fresh request may paint the
label, with no new window or focus change.

For the fresh request, `handle.allocate()` sets the position and
size, adds the empty label to `Main.uiGroup` and reads its allocation
box. On Mutter 48.7, [reading a pending allocation](https://github.com/GNOME/mutter/blob/48.7/clutter/clutter/clutter-actor.c#L8587-L8594)
can run the [stage's queued layout](https://github.com/GNOME/mutter/blob/48.7/clutter/clutter/clutter-stage.c#L973-L998).
This may run callbacks for other actors. Recheck the request and
the empty label after the call. Reject a missing, shifted or resized
box. Reveal still checks the transformed bounds before showing text.

The line `Fresh reveal to paint (us)` gives one monotonic sample.
Start just before asking GTK to send the signal. Stop in the first
`paint-view` callback after reveal. If the label is unmapped or
below full opacity then, fail even if a later frame would pass.
A missing signal or paint fails after 2.5 seconds. Count a sample
only if the Restore and Surface checks pass. Report median and p95
separately for each display size. This includes the private bus
round trip, placement and allocation in a synthetic Shell session.
It excludes speech, result generation and physical display time.

The fixture draws a fixed synthetic weather label in Shell. There is
no connection for the app to send text, images, scripts or actor IDs.
The existing tray still handles the waiting state. This experiment
does not display any real result or change the installed app.

1. Give `prepareSurface(global, Main, sizes, observe, actor)` a fresh
   transparent, detached `St.Label` with plain text and no separate
   accessible name. The observation supplies the stable request
   context without a window exemption. All Meta windows count as
   potential blockers. Keep the handle from the start of allocation.
2. Keep the label clipped, non-reactive and unable to take focus.
   Call `handle.allocate()` once. It keeps the label transparent at
   `handle.rect`. If it returns false, abandon that request.
   Call `handle.reveal()` once after success. It arms
   the paint guard and checks the measured bounds against a fresh
   snapshot before raising opacity. Call `handle.cancel()` on Stop
   and before destruction, even while waiting for allocation. Test
   Stop both while pending and immediately after reveal, before
   the first visible paint. A delayed reveal must fail.
3. Observe Shell key focus, window focus and GTK maps. Check that a
   reactive pick at the label's centre misses it. Move only the
   private GTK blocker into the label and back. The label must be
   hidden by the first overlapping paint and stay hidden. Maximize
   the blocker and verify that a new request finds no free space.

In a separate disposable session run the same command with
`CACHIVACHE_TEST_SURFACE=workspace`. After a visible paint the
fixture switches to a second workspace and back before the next
paint. The workspace signal must hide the actor synchronously.
The next snapshot alone would see the original workspace again.
Look for `Workspace check passed`. This run deliberately switches
workspaces, so measure focus in the first run only.

This checks a single clipped label on one monitor. It does not prove
pixel bounds for effects, focus behaviour for interactive controls,
or safe use with a real request. Keep this path disconnected. No app
payload or disclosure acknowledgement belongs in this test.

## Reading a workspace

Call `planForShell(global, Main, sizes, request)` from inside Shell. Construct
`request` locally. Never copy these fields from a client message.

- Supply a fresh opaque `context` for each authorized request. Keep the
  same object for its checks and discard it on disconnection.
- Provide `monitor` to select a monitor by index. Omit it to use the
  focused window's monitor or, without focus, the primary monitor.
- Set `stable` to true only when the scene is complete and stationary.
  The reader covers the frame, buffer and transformed actor together.
  Decline transitions, other visible surfaces and effects such as shadows
  that cannot be accounted for by these bounds or the work area.
- For an existing view, supply its independently verified Meta.Window as
  `verifiedTarget`. For a new view, omit it until the first recheck.

The reader checks the active workspace against the compositor's window
actors. A missing expected actor, unknown geometry or unavailable Shell API
means no placement. It includes mapped actors even when the workspace list
omits them. Each list is capped at 128 entries plus the verified target,
including hidden entries. No list leaves Shell.

A plan exposes only `rect`, `cancel()` and `revalidate(nextRequest)`.
Recheck with fresh observations and the verified view before showing it
and on every change. A hidden actor can be measured before it is mapped.
A successful check says only that its measured bounds fit. A failed check
or cancellation ends the request permanently.

For an already open shared window, call
`planReuse(global, Main, sizes, request)` with the same inputs and a
freshly verified target. Supply only sizes known to fit the content.
It accepts only a mapped actor at full paint opacity whose current
outer bounds already fit. It never searches for another position.
An unmap or fade on recheck cancels the plan permanently. Keep results
pending on refusal. A reuse plan grants no permission to map, raise,
resize, move or activate a window.

## Withdrawing an in-place result

Create one `arm = createReuseGuard(global.stage, withdraw)` per
verified view. After accepting a fresh authorized request, call
`arm(request, plan, observe)` before switching pages. Use that
request as the context of both the reuse plan and the synchronous
observations. The guard checks immediately and before each paint.

A replacement takes ownership before cancelling the old plan and
disconnecting its hook. A delayed old callback cannot withdraw the
replacement. Failure to start returns null. A failed check or missing
hook cancels the plan and calls `withdraw(request)` once for the
current owner. Call the returned stop function on cancellation,
disconnect or disable, even if no further frames arrive.

Withdrawal must synchronously suppress the surface. A message to GTK
could arrive a frame late. On Mutter 48.7, zero opacity alone left the
actor selectable. Only the fixture sets opacity and hides its own actor.
The private pipe tests delayed delivery to GTK. The ID correlates a
reply with a request and does not authenticate a peer. Real integration
must authenticate the connection and invalidate both ends on disconnect.
The fixture covers cancellation during the switch and delivery on
an empty page and one with a single unread answer. Confirmation applies
only to the unread count. It cannot authorize a camera or provider
disclosure. Larger pages, withdrawal during confirmation and peer loss
remain unverified. Keep the prototype disconnected.

The headless checks cover synthetic windows and labels only. Bounds
of actual app content and ownership, first-frame and focus behaviour
on the installed desktop still need verification.

## Geometry calculation

Call `planPlacement(scene, sizes, current)` once per verified request. Build
the snapshot inside Shell. Never send it to the app or log window data.

- Set `available` to true only with a complete, current snapshot outside
  lock, overview, transitions and fullscreen. Refuse on uncertainty.
- Supply an opaque `context` token that changes when the connection,
  workspace, target monitor or scale changes. Do not use a window object.
- `area` is the selected monitor's usable work area after panels and docks.
  `windows` contains every visible blocker, including dialogs, sticky
  windows, and windows crossing from other monitors. Include shadows and
  decorations. Exclude only the verified target itself. Supply unpadded
  outer bounds. The calculation rounds out and adds eight logical pixels
  per side. Above 128 blockers it declines the request to bound work on
  the Shell thread. It never drops individual blockers to make room.
- All rectangles use `{x, y, width, height}` in logical pixels. Work area,
  measured target and one or two acceptable outer sizes (`{width, height}`,
  wide first) must be integral. Pass an existing target as `current` only
  when its identity and bounds are known. Omit it for a new view.

A null result means no placement. Otherwise, `rect` gives the proposed
position. Before the first visible frame and on each change, call
`revalidate(freshScene, actualOuterBounds)`. A false result is permanent.
Keep the view hidden or withdraw it immediately. Call `cancel()` on Stop,
mask, disconnect or disable. Only a new request can try again.

The calculation cannot authorize a reveal, verify identity, prevent focus
transfer or confirm a visible disclosure. Shell integration still needs to
prove those properties before using a real window. Installation and
enablement require Sergio's separate approval.

## Offline check

From the repository root, run `node clients/linux/desktop/tests/placement.mjs`
or `gjs -m clients/linux/desktop/tests/placement.mjs`. The test uses synthetic
bounds and compares the result with every possible integer position on
1,000 small layouts. It also checks cancellation and withdrawal. No display
or session bus is needed.

Run `node clients/linux/desktop/tests/snapshot.mjs` (or use `gjs -m`) to
exercise the reader with synthetic windows, monitors and actor changes.
The session checks interrupt positioning, sizing, attachment and
allocation. After cancellation the label must be empty and detached,
the deadline timer removed and the same request refused. A callback
inside layout cannot reveal the label or start a second allocation.

The [headless surface check](#trying-a-fresh-surface-without-a-window)
cancels from `notify::allocation`. Check that the label is empty,
unmapped and detached immediately and after the next paint, and
that a late reveal fails. Calling `allocate_preferred_size()` by
hand left Clutter trying to allocate the detached label again on
GNOME 48.7. Treat `Spurious clutter_actor_allocate` as a failure.
Keep cancellation synchronous.

## Checking the launched process

In the private headless command use `CACHIVACHE_TEST_SURFACE=pending-owner`
or `CACHIVACHE_TEST_SURFACE=visible-owner` alone. Look for
`Launch check passed` and `Owner check passed` in each run. Keep
the test on a private bus. The fixture starts a second child
(`/usr/bin/cat` waiting on an empty pipe) and checks that the actual
app's unique sender cannot be bound to this other process.

Call `createSurfaceSession(global, Main, proxy, sender, child, lookupPid, clock, newRevealPath, onDisable)`
only from a trusted launcher. The offline runner supplies these inputs.

- `Main` comes from Shell. The proxy observes the well-known app name
  on the private bus without activation or property loading.
- `child` is the launcher's own `Gio.Subprocess`. Read the unique
  sender from that child's private pipe in the GTK fixture. For
  the desktop launcher, use the candidate owner described below.
  Never take a PID or a process handle from a placement request.
- `lookupPid(connection, sender)` asks the bus for
  `GetConnectionUnixProcessID` on the proxy's connection with a
  one-second timeout. The session watches ownership before starting
  the query and checks the child and owner again after the reply.
- Import `clock` from [clock.mjs](clock.mjs) inside Shell. Both the
  deadline source and the local paint checks use GLib monotonic time.
- `newRevealPath()` creates a fresh D-Bus object path for each verified
  binding. The fixture uses a new GLib UUID with hyphens removed under
  `/test/reveal/`. Never recycle a path or accept one from the app.
- The optional `onDisable()` callback removes the listener for this
  binding. It runs once when the session ends, including on failed
  verification, so allow for a listener that was never attached.
  The path is already invalid. Even if the callback throws, the
  session still cancels the label and disconnects the owner watch.

Reject a null session or a false result from `await session.ready`.
Preparation returns null while the check is pending. Disable and
ownership changes invalidate even a successful late reply. On reveal
and before each paint the guard checks the child identifier, cached
owner and connection state locally. It rejects a closed connection
even while the proxy still remembers its owner.

## Disable and re-enable in a private Shell

Use the [headless command](#headless-wayland-check) on GNOME Shell 48 or 50
with `CACHIVACHE_TEST_SURFACE=lifecycle` inside `env -i`. Run at both
1366 × 768 and 1366 × 960. Look for `Early disable check passed`,
`Name loss check passed` and `Lifecycle check passed`.

The test loads [a fixture](../tests/cachivache-lifecycle@example.org/extension.js)
directly from the checkout. It calls the Shell 48 extension manager's
internal lifecycle methods to run the hooks without installing files
or changing extension settings. The runner provides the binding for
its own GTK child. No process starts from the enable hook.

- Hold the first PID reply until a replacement session is ready.
  The old verifier must fail and leave no reveal path.
- On a separate binding, the test observer waits for the actual
  `Disable` signal before starting the GTK sender. Shell and its
  bus connection stay alive, but the extension has already detached
  its listener. GTK must report that binding retired and leave the
  first request number available for the next session.
- Disable with a transparent label and again after a visible paint.
  Both the label and its accessible text must be gone before the
  disable call returns and stay gone through the next paint.
- Keep one [RevealSender](reveal_sender.py) in the GTK child.
  After verification, the fixture listens for private signals from
  that child. It handles each signal as it arrives. GTK waits for
  Shell to allocate or paint before sending the last reveal.
- Reserve five numbers on each of the first seven bindings. Hold
  the first two synthetic reveals in Shell before placement. GTK calls
  the stage's Stop after sending the first and Mask after the second. Release each
  request once its withdrawal arrives. Neither may reach the result
  reader. The third number can place a label.
  Leave the first label transparent and reveal the next six.
- Hold the fourth request in Shell and the fifth callback in GTK.
  On explicit disable the extension removes its listener and sends
  an empty `Disable` signal to GTK on that binding's reveal path.
  Both processes stay connected. GTK runs the held callback and
  checks that it cannot queue a replacement. The test pipe reports
  the retired path without instructing GTK to unbind.
- Retry the held request on the disabled session, then send a
  probe to its old path. An independent listener must receive the
  probe while the fixture's signal count stays fixed. Expect four
  reveals and two withdrawals per binding, plus one more withdrawal
  on each of bindings six through eight.
- After rebind, try the old request and the previous placement
  number before any newer cancellation. Run the old GTK callback
  before reserving a new number. It must send nothing on either path.
- On the fourth confirmed binding, keep the extension enabled and the GTK
  process alive. Have GTK release its well-known name on the private
  bus. By the end of the owner notification, the listener, reveal
  path, label and accessible text must all be gone. GTK runs the
  held callback on its own loss notification. It must send nothing
  and refuse new work without a reset over the test pipe. Send a
  separate probe from the same connection to the old path. Only
  the independent listener may receive it. Check the next paint
  before disabling the extension.
- Before disabling the extension, let the same GTK connection reclaim
  the app name with `DO_NOT_QUEUE`. Wait for the proxy to report
  the original unique owner. GTK must still refuse new work. Retry
  the held request and send another probe to the retired path.
  Neither may reach placement. Check the listener, label and
  accessible text again through the next paint.
- Disable and re-enable for a fifth binding. Check the child's PID
  again and require a new reveal path. Before sending Stop or Mask,
  reject request 19 on the retired path and the already displayed
  request 18 on the new path. Only fresh request 23 may paint.
  Look for `Recovery check passed` and `Lifecycle check passed`.
- On bindings six and seven, wait for an opaque paint before asking
  GTK to dismiss the answer (Stop for 28) or clear the stage (Mask
  for 33). Check for one unread answer before each action and none
  afterwards. The view must stay unmapped.
- In the signal handler, check the label is still visible and its
  accessible name and child text match the synthetic answer. Apply
  the withdrawal. Before returning, the label must be transparent,
  unmapped and detached, both accessible texts empty and the handle
  unable to reveal again. Check the next paint while the same helper
  still listens. Look for `Visible Stop check passed` and
  `Visible Mask check passed`.
- Keep the eighth binding active across two synthetic answers. After
  withdrawing 36 and 37 as above, paint 38. Let GTK start a second
  request with a distinct card ID. Its Working mark must send Stop 38
  and clear the label and accessible text through the next paint.
  Hold the second answer until this happens.
- Deliver the marked answer. Only its matching `shown` reply may
  trigger Reveal 39. Allocate a separate label with different synthetic
  text and verify that text is absent until reveal. After an opaque
  paint, replay the original Stop 38 inside Shell and require another
  opaque paint with the new accessible text. The old label must stay
  clear. GTK and the tray must count both answers as unread without
  mapping the view. Disable must retire the new label as well.
  Look for `Replacement check passed`.
- After the last disable, GTK must refuse to queue new work.
  Check for extra app window maps, window or Shell key focus
  changes and changes to either extension list.

The manager unloads the fixture before the test exits. This checks
the hooks in a disposable session. The lifecycle and surface checks
each passed at both heights on Shell 48.7 and 50.2. In additional
50.2 runs with WebKit, the notification timer sometimes fired after
Shell disposed of the tray during shutdown. Count a critical error
as a failure even after a passing verdict. Installed use and the
real screen shield still need separate verification.

## The desktop launcher and an existing app

For #709 the proposed trust boundary is the launch itself. Only an
explicit local launch through a trusted Shell action could start a
placement session. Enabling the extension, receiving a message or
seeing an app name appear must never start a process. The current
installer, app grid and login entry stay unchanged.

1. Observe the app name without activation. If the app is already
   running independently, leave it alone. Keep the tray path. Never
   adopt a process, restart it or send it a command to prove identity.
2. For a requested start with no owner, the trusted launcher would use
   the fixed installed `cachivache-app --background` entry point in a
   trusted launch environment. The script uses `exec` to run Python
   in the same process. Keep the resulting `Gio.Subprocess`. Accept
   no caller-supplied executable, interpreter, arguments or environment.
3. Treat the first unique owner as a candidate. Pass it to
   `createSurfaceSession` with that live child. A concurrent start can
   win the name and receive the forwarded invocation. Refuse the
   mismatch even when the invocation exits successfully. Stop observing
   on a timeout, disable or owner loss. Never retry with a new owner.
4. A verified launch identifies a peer only. A future request must
   come from that unique sender on the same connection and carry
   fresh, one-use reveal intent as in [ADR 0005](../../../../project/decisions/0005-quiet-results.md).
   Discard all pending work on teardown. A relaunch starts empty.

To check the process boundary, run the [headless command](#headless-wayland-check)
with `CACHIVACHE_TEST_SURFACE=app-launch` inside `env -i`. Look for
`Desktop launch check passed`. The test uses the checkout's real
launcher and a fresh empty configuration directory. Three missing
`app.toml` messages are expected. No supervisor or voice services run.
The fixture waits for the app's action list before signalling shutdown
because owning the name can precede installation of the signal handlers.

The test deliberately runs a second background invocation while the
first is alive. It checks rejection of the second child, a synthetic
label paint for the first, withdrawal on exit, and rejection of the
old session after a fresh launch. No desktop window may map and focus
must stay put. No request interface or launch action is installed.
This cannot authenticate a separately started app or protect against
a modified installation. Six private runs on Shell 50.2 passed with
an empty configuration. Configured services remain unverified.

## From a spoken request to a Shell signal

[ShellPageState](result_request.py) extends the embedded stage's
[PageState](../cachivache_desktop/stage_page.py) in the offline
prototype. Use one state and one sender on the GTK main loop.

1. When the host accepts a fresh Working timestamp, reserve a callback
   on the current sender. A missing binding loses this opportunity.
   Never reserve again when the result arrives or a helper connects.
2. Let the stage match the marked card and current `shown` reply,
   including a stream update within the original 30-second deadline.
   Only its one-use reveal triggers the reserved callback. Switching
   helpers or withdrawing the request invalidates that callback.
3. Pass a quiet availability update to GTK. The item stays unread
   and the app does not open a window, even if no signal was sent.
   Only a sequence number crosses the private bus. A renderer reply
   proves neither visibility nor permission to capture.
4. Keep the requested card ID locally after sending. Stop on dismissal
   or eviction of that card, renderer loss or a newer accepted request.
   Withdraw the old request before reserving the new number. Dismissing
   another card in the rail leaves the request alone.
5. Mask clears the stage and sends the same inclusive limit with the
   Mask signal. Closing or disconnecting the stage also takes this
   path. No signal confirms that the screen is clear.

Run `.venv/bin/python -m pytest tests/test_result_request.py` from the
repository root. The [private Shell test](#disable-and-re-enable-in-a-private-shell)
uses this state for the fresh reveal in each binding. It supplies
synthetic renderer replies for a marked answer, a duplicate and an
unmarked update. Only the first reply may reach Shell.

With WebKitGTK 6.0, set both `CACHIVACHE_TEST_SURFACE=lifecycle`
and `CACHIVACHE_TEST_WEBKIT=1` inside the headless command's
`env -i`. The hidden stage now renders Working and an answer in
each binding. Its own `shown` reply drives delivery. Check for
`Recovery check passed` and `Lifecycle check passed` at both sizes.
Bindings six and seven exercise dismissal through `StageWindow.show`
and clearing through `StageWindow.mask`. Binding eight delivers both
answers through the hidden WebKit view. GTK reports local completion
on the private test pipe. Shell independently checks its synthetic
label. Neither observation authorizes capture. The installed app
keeps its existing GTK path.

On GNOME Shell 48.7 with software rendering and WebKitGTK 2.52,
40 more private sessions timed the visible cases under concurrent
test load. In a disposable copy, read `clock.nowUs()` just before
`exchange` sends the withdrawal command, after the synchronous
clear check and at the first subsequent `paint-view`. Both columns
include the test pipe and bus delivery. Each pair is median / p95
in milliseconds over 20 runs at that size (nearest rank).

| Size | Action | Through handler | Through next paint |
| --- | --- | --- | --- |
| 1366 × 768 | Stop | 1.44 / 2.07 | 4.78 / 7.23 |
| 1366 × 768 | Mask | 1.46 / 3.60 | 4.70 / 6.33 |
| 1366 × 960 | Stop | 1.42 / 3.54 | 4.51 / 6.75 |
| 1366 × 960 | Mask | 1.30 / 6.76 | 4.66 / 7.85 |

These observations cover the actor and accessible text only. They
do not measure physical display or capture latency.

### Replacement timing in the fixture

At 1366 × 768 on the same headless setup, the runner used to check
for the second answer every 25 ms. Waiting for its signal directly
removed most of the delay between receipt and allocation.

| Interval | Poll every 25 ms | Wait for signal |
| --- | --- | --- |
| Command to receipt of Reveal 39 | 8.52 / 21.79 | 10.77 / 21.68 |
| Receipt to start of replacement placement | 17.02 / 22.58 | 0.41 / 1.14 |
| Start of placement to first opaque paint | 2.45 / 6.87 | 4.80 / 11.35 |
| Command to first opaque paint | 28.46 / 36.09 | 17.62 / 24.15 |

Values are median / p95 milliseconds (nearest rank) in 20 alternating
pairs under concurrent test load. In disposable copies, record
`clock.nowUs()` before sending `sender-finish`, when the listener
stores Reveal 39, on entry to `paintReplacement` and on its first
opaque `paint-view`. Compare `waitFor` with `waitForEvent` for this
reply only, reversing run order each pair. All runs reached the
lifecycle verdict. Four polling runs logged errors during GNOME
shutdown afterwards. The timings include those runs and apply only
to the synthetic test, starting after the previous label is gone.

## Cancelling queued sends in the app

[RevealSender](reveal_sender.py) is the app side of the offline
prototype. Keep one instance on the GTK main loop for the app's
lifetime. The counter survives a change of helper.

1. In the private Shell test, GTK records its direct parent's PID
   once at startup. Shell provides its unique bus name and fresh path
   over the inherited launch pipe. Call
   `watch(connection, app_name, destination, path, launcher_pid, emit, ready, disabled)`.
   GTK waits for its own connection to own the well-known app name
   and for the unique helper name to appear, in either order. It then
   asks the bus for the helper's PID with `GetConnectionUnixProcessID`.
   The lookup is asynchronous with a one-second timeout. A mismatch
   or error removes both name watches and the signal subscription.
   After a match, GTK sends a unicast `Check` with a fresh UUID on
   the reveal path. Only the verified child can ask the active
   listener to echo it in `Ready`. GTK accepts that reply once, from
   the same unique sender on the same path. A failed send or a
   one-second timeout also tears down the binding and reports disable.
   Discard requests until `ready()`. The trusted `emit` callback
   sends one uint32 to the verified destination and reveal path.
2. Call `queue()` when accepting a requested result, before scheduling
   work. Keep its one-shot callback with that result. A newer request
   supersedes it. A missing callback means stay quiet. Never call
   `queue()` again to retry a delayed result.
3. Supply `cancel(member, number)` to `watch()` for private Stop
   and Mask signals. The stage calls `interrupt()` synchronously.
   It drops queued work and sends the highest number issued on this
   binding once per limit, even after delivery. A replacement helper
   never receives the previous limit. A failed bus send retires the
   binding. Without a cancellation callback only local work is dropped.
4. When GTK learns that either name is gone, it drops the binding
   and queued work, even if both connections are still open. App name
   loss also calls `disabled()` if supplied. Recovering the name
   requires a fresh `watch()` and verification. Late callbacks cannot
   retire that new binding. GTK checks for a closed local connection
   just before emitting.
5. Shell can stay connected after unloading the extension. Listen
   for an empty unicast `org.example.CachivacheTest.Disable` from
   the same unique sender on the current path, including during
   the name, PID and listener checks. On receipt, cancel any timer,
   drop pending work and remove both name watches and the signal
   subscription before calling the
   optional `disabled()` callback.
   Call `bind(None)` for local teardown. Shell must still refuse
   requests already in transit. This test signal grants no authority
   to display a result or capture the screen.

The test assumes a trusted direct launch in one PID namespace. The
PID check ties a bus connection to the launcher. It cannot establish
trust in the launcher itself or identify a particular extension in
Shell. Never infer a helper from an arbitrary parent, an advertised
PID or a well-known name alone. The handshake covers disable
before subscription. It grants no reveal permission. The installed
app stays on the tray path.

Run from the repository root with PyGObject and a local D-Bus daemon.
The test starts its own bus. No extension or desktop session is needed.

```sh
/usr/bin/python3 clients/linux/desktop/tests/reveal_dbus.py
.venv/bin/python -m pytest -q tests/test_reveal_sender.py
```

Across 40 rebinds the receiver saw only reveals 2 and 5, Stop 3 and
Mask 4, in that order per trial. Removing the pending reset in
`bind` let reveal 1 reach the new path.

In 40 trials GTK gives up the app name and another connection takes
it. After notification the held callback must send nothing. GTK must
refuse a new binding to the same helper while the other connection
owns the name. Once GTK owns it again, only a fresh binding can send.

The startup test lets the first probe time out, then retries on the
same path. A reply from another sender or path, a replay of the old
probe and an empty reply leave GTK unbound. Repeating the correct
reply must not call `ready()` twice.

In 40 trials with a live peer and a mismatched launcher PID,
GTK refused to queue work. Each retry with the correct PID sent
one fresh number. Delayed success, timeout and mismatch replies in
the unit tests left replacement work intact. As a negative check in
the [private Shell test](#disable-and-re-enable-in-a-private-shell),
substituting GTK's own PID for its parent's prevented allocation at
both display sizes.

The test also disconnects 40 helpers on the private bus. It counts
emission attempts locally because a send to a vanished destination
could go unnoticed. After each loss notification it runs the held
callback before any rebind or new request. Only the 40 fresh numbers
(1, 3, …, 79) may reach the emitter. Finally it closes the local
connection and runs a queued callback before the main loop resumes.

In 40 more bindings the helper stays connected. A foreign sender,
a previous path and a nonempty signal must all leave fresh work
alone. The current helper disables the sender once, even if it
repeats the signal. A later message on the same connection bounds
each check. Nothing here enables display in the installed app.

## One reveal per request

In the offline prototype, wait for launch verification before
listening for requests. Call `session.prepare(message, sizes, observe, actor)`
once for a new result. Build `message` inside Shell.

- Take `connection`, `sender` and `path` directly from the receiving
  D-Bus callback. Check the launch connection, verified unique name
  and original object path. Never substitute the current path when
  dispatching queued work.
- The app supplies only `sequence`, an increasing positive uint32
  for that launch. Never wrap or reset it when the helper reconnects.
  At exhaustion refuse further requests for that launch.
- A reveal on the wrong path cannot spend a number. A valid request
  spends its sequence before checking for a busy slot
  or reading the desktop. A cancellation or a failed placement cannot
  be retried when a gap opens. A foreign sender cannot advance the
  counter. Shell keeps only the largest number for each live child
  handle, including across a rebind to the same handle.

## Delayed reveals after reconnect

The largest sequence seen by Shell cannot cover a signal still in
transit. After `await session.ready` succeeds, give the verified child
`session.revealPath` for new requests only. The private fixture uses
its existing pipe. Disable or owner loss retires the path. Drop queued
work at the sender too. Never resend an old result on a fresh path.
The path distinguishes bindings of the same child. The child and
sender checks still establish identity.

The [owner tests](#checking-the-launched-process) use unicast signals
on a private bus. After the first label expires, Shell sends itself
99, which must be refused. The GTK fixture sends 2 and gets a placement.
Hold the callback metadata for 3 before disabling the helper. After
rebinding to the same child, reject 2 and 1 on the new path and 3 on
the retired path before reading the desktop. On the new path, let 4
expire in the queue and place 5. Look for `Queue expiry check passed`
and `Rebind check passed` in both modes.
The separate desktop launcher check simulates message metadata and
verifies that a replacement process can start at 1 with a new sender.

## Result expiry

The private owner test creates result 4 with a 50 ms lifetime before
asking GTK to send it. Shell holds the signal until the original
monotonic deadline. The first placement attempt must consult the
result exactly once and refuse it. Replaying the same signal must
fail before reading a replacement with a later deadline. The same
label and verified binding must still work for result 5. This checks
the time before allocation separately from the idle expiry timer.

The trusted `observe()` callback returns the current live result or
`null`. Keep its state local to the verified launch. Match the incoming
sequence to the one already assigned to that result. Never stamp a
delayed request's number onto whatever is current when it arrives.

- Give each result a fresh `context` object, even when its text or
  card ID matches an earlier one. Use `stable: true` only while it
  can be shown. Cancel the handle synchronously on Stop, mask,
  replacement or reload, even between paints.
- Set `expiresAtUs` once at the source of the result, in absolute
  monotonic microseconds. This is the result's lifetime, including
  time spent waiting for delivery. A refresh cannot extend it.
- The helper refuses stale observations before placement. It checks
  the deadline again after layout, on reveal and before every paint.
  A GLib source retires even an idle label on the main loop.
  Cancellation removes the source and frees the slot. The original
  sequence stays spent.

Look for `Expiry check passed` in both owner tests. The GTK fixture
sends 1 for a synthetic result with a 500 ms lifetime. One test leaves
the label transparent after allocation. The other waits for a visible
paint. Both must hide and unmap without a second request.

The fixture supplies the live state locally. The offline stage can
withdraw requests, but the installed app has no Shell request interface.
Connecting live results and verifying capture safety remain open.

## Stop and capture mask

In the offline helper, call `session.cancelThrough(message)` in the
Stop or Mask signal callback. Use the same verified connection and
unique sender as for a reveal. The app sends the highest request
number it has issued for this launch, including requests still in
transit. Neither signal needs any result content.

- Retire the pending or visible label synchronously if its number is
  at or below that limit. A busy slot can still hold an older label.
- Spend all numbers through the limit, even with no current label.
  Disabling the helper and rebinding to the same child cannot revive
  them. A delayed cancellation leaves a newer result alone.
- The caller must stop issuing requests during capture. Only a fresh
  authorized result can reveal later. A cancellation is **never**
  permission to capture. The prototype sends no mask acknowledgement.
  End-to-end confirmation that the compositor and accessibility tree
  are clear remains a prerequisite for integration.

Run the private headless command with
`CACHIVACHE_TEST_SURFACE=pending-cancel` and then `visible-cancel`.
Look for `Cancellation check passed`. The GTK fixture sends Stop
before request 1 arrives, Stop for 2 and Mask for 3. Both cases check
the label inside the receiving callback and on the next paint. Neither
a foreign sender nor an older signal may hide the current label.
This measures behaviour from delivery. It excludes bus latency.

## Label accessibility during masking

An invisible label can still expose its name and text through ATK.
On Mutter 48.7 the synthetic label retained all 15 characters at
zero opacity and after hiding. Removing the actor alone left the
original text object readable.

- Prepare the label before parenting it. The helper keeps the text
  out of the attached label until the reveal guard passes. Leave
  its text and accessibility properties under the helper's control
  until cancellation.
- Cancellation hides the label, clears its text and removes it from
  its parent. The caller still destroys the actor. A cancelled
  handle can never repopulate the label.
- Look for `Accessibility check passed` in both [cancellation
  tests](#stop-and-capture-mask). The test retains the same label
  and child accessibility objects across the transition. Both start
  empty. In the visible case both expose the synthetic result.
  Stop and Mask must leave them empty and the label detached inside
  the receiving callback and again at the next paint.

These checks cover the local Shell objects only. They cannot revoke
a copy held by an external client or verify a captured frame. The
prototype sends no mask acknowledgement.

## First painted frame after Stop and Mask

Only in the disposable headless command above, add
`CACHIVACHE_TEST_SURFACE=visible-frame` inside `env -i`. Use one
unscaled virtual monitor. Run at 1366 × 768 and 1366 × 960. Expect
`Frame check passed for Stop` and `Frame check passed for Mask`
alongside the accessibility and cancellation checks.

The opt-in test copies just the 320 × 88 synthetic label rectangle
from the view framebuffer in Clutter's `after-paint` signal. It
checks the blue fill and near-white lettering against the transparent
baseline. Before the GTK fixture sends each interruption, the test
arms a one-shot read for the first paint following delivery. It
copies those pixels before returning from the signal, then compares
all 112,640 RGBA bytes with the baseline in memory. A later redraw
cannot replace that sample. No image is written to disk.

This checks the compositor's view with a static background. It
cannot establish what a screen share has already queued or when a
client can safely resume capture. There is no mask acknowledgement.

## Queued Wayland frames

A clean paint does not empty a screen share's queue. The Linux
[PipeWire reader](../../src/pw.rs) uses the producer's timestamp
even when a buffer arrives late. A frame produced before the mask
cannot prove freshness after it. A missing timestamp gives no proof.

A new timestamp alone is insufficient. Shared memory can be reused.
The reader skips empty or corrupt chunks, gaps, corrupt buffers,
codec headers and frames that require a previous frame to decode.
Skipping leaves the previous picture and its original age together
while the source is streaming.

When PipeWire reports a pause, disconnect or error, the reader
drops the cached picture. A late callback while paused returns
its buffer without publishing it. A resumed stream has to supply
another picture. This cannot retract an earlier copy or detect
a stalled source that still reports itself as streaming.

A withdrawn or unreadable video format invalidates both the
picture and its layout. A change in pixel order or dimensions
also retires the cached picture. The reader waits for another
buffer in the negotiated format. In 20 private trials a replacement
source switched from 16 × 8 BGRx to 32 × 12 RGBx. All 20 produced
the expected dimensions, stride and pixel order.

On Linux with PipeWire development headers and Clang, exercise the
reader with synthetic shared memory and no running stream from the
repository root.

```sh
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-linux --features pipewire --lib pw::tests
```

To check timestamps through a running stream, run this opt-in test
from the repository root. It needs the cached Cargo dependencies,
a C compiler, pkg-config, Python 3, PipeWire with `pw-link`, and
Bubblewrap with permission to create namespaces.

```sh
clients/linux/tests/stream_time/run.sh
```

The [fixture](../../tests/stream_time/) starts a private daemon and
links a 16 × 8 synthetic video source to the Linux reader. Each pixel
identifies the timestamp case. The reader sets a boundary before
connecting. All four pictures arrive later. Only a current timestamp
may put the picture after that boundary. A timestamp five seconds
in the past puts it before the boundary throughout the four-second
trial. Future and invalid timestamps must leave its age unknown.

All four cases passed in 20 independent runs with PipeWire 1.4.2.
Substituting the arrival time for a valid production time failed on
the delayed picture. This tests transport with synthetic timestamps.
It does not verify the timestamps GNOME assigns to a real paint or
authorize a capture.

## Mask timing in a headless stream

Run only on a disposable Linux cloud machine with the packages for
the [headless test](#headless-wayland-check), the cached Linux client
dependencies, PipeWire development headers, Clang, PipeWire and
`pw-link`. From the repository root run

```sh
clients/linux/desktop/tests/wayland_stream.sh
```

The runner builds a test reader and runs the visible frame check
at both heights inside Bubblewrap. It starts a private session bus,
software compositor and PipeWire daemon with a dummy driver. There
is no session manager or desktop portal. Before starting the stream,
the fixture checks that the compositor is headless and owns the
screen cast service. It requests only the synthetic 320 × 88 label
area from that compositor.

The [reader](../tests/wayland_stream.rs) samples the Linux client's
latest picture. It saves the background in memory before reveal,
checks the visible blue fill and waits for the RGB bytes to match
the background again. Only state names and monotonic times go back
to the fixture. The latest observed changed picture must predate
Mask delivery. The first observed return to baseline must follow it.
A missing time, incomplete sequence or failed link fails the check.
Look for `Stream check passed` and `Cancellation check passed` twice.

On Mutter 48.7 with software rendering, all 40 isolated runs
passed. From Mask delivery to the first observed clean picture,
the median and p95 were 8.11 and 11.13 ms at 1366 × 768 and
10.05 and 19.11 ms at 1366 × 960 (20 each). Giving the last
changed sample the clean sample's time made the check fail even
though the paint test passed.

Polling can miss intervening pictures. This cannot certify every
queued frame, authorize capture or establish what the installed
GNOME 50 session will do.

## App exit and helper disable

The pending case keeps a label transparent after allocation. The
visible case waits for a visible paint. Each case disables the
session, then creates a fresh session and quits the fixture app.
Both labels must be hidden by the first paint after disable or
notification of owner loss. Neither a late reveal nor another
owner of the same name can revive a session.

- Keep one placement at a time. Cancel the old handle before preparing another. An ordinary
  withdrawal frees the slot. Call `session.disable()` before tearing
  down the helper. Disable and any owner change end the session and
  cancel even a placement waiting for allocation.
- The bus delivers name changes asynchronously. This test measures
  from the notification. The delay between exit and notification is unknown.
  The proxy exposes no service. The fixture still uses only a local
  synthetic label and no real result or launch credential.

## Overview and lock transitions

Run the private headless command with `CACHIVACHE_TEST_SURFACE=overview`
and then with `CACHIVACHE_TEST_SURFACE=lock`. Look for
`Privacy check passed` in both logs. Each run first interrupts a
pending label and then interrupts a fresh label after a visible paint.

- The overview case opens Activities inside the disposable Shell.
  The `showing` signal must hide the label synchronously. The fixture
  observes a paint in Activities and another after returning.
- The lock case pushes and pops `unlock-dialog` on a separate GNOME
  `SessionMode` instance between paints. It checks the lock flag and
  immediate withdrawal before returning to user mode. This exercises
  the mode signals without locking a desktop or testing the screen
  shield itself.

Every session mode update retires the current placement. A snapshot
alone can miss a lock and unlock between frames. The caller needs a
fresh request after returning, even if the desktop looks identical.
An unavailable signal prevents preparation. Snapshots also refuse the
login screen or an unknown greeter state.

## Fractional scale and the gap beside a window

Use the [private headless command](#headless-wayland-check) with
`--virtual-monitor=1920x1200`. Add `XDG_CURRENT_DESKTOP=GNOME` and
`CACHIVACHE_TEST_SURFACE=scale` inside `env -i`. Without the GNOME
desktop identifier, Mutter 48.7 can ignore the requested scale.
Insert this block just after `mkdir -m700` inside the disposable shell.
Its home lives on the private tmpfs. Never use a desktop profile.

```sh
test "$HOME" = /tmp/home || exit 1
mkdir -p "$HOME/.config"
cat >"$HOME/.config/monitors.xml" <<'XML'
<monitors version="2">
  <configuration>
    <logicalmonitor>
      <x>0</x><y>0</y><scale>1.25</scale><primary>yes</primary>
      <monitor>
        <monitorspec>
          <connector>Meta-0</connector><vendor>MetaVendor</vendor>
          <product>MetaVirtualMonitor</product><serial>0x00</serial>
        </monitorspec>
        <mode><width>1920</width><height>1200</height><rate>60</rate></mode>
      </monitor>
    </logicalmonitor>
  </configuration>
</monitors>
XML
```

These virtual monitor identifiers worked on Mutter 48.7 and 50.2. Look for
`Scale check passed`. The fixture requires a 1536 × 960 logical stage
and checks that the monitor and paint view both report 125%.

The fixture moves its own GTK window so the left edge of its buffer,
including the shadow, lands at 1501.25 physical pixels. The visible
label ends at 1491.25. Rounding both rectangles outward leaves nine
whole pixels clear. Moving the window one logical pixel toward the
label cuts the required eight logical pixels to seven. The label must
already be hidden at that paint and stay hidden when the gap returns.
This measures transformed geometry. Actual pixel coverage remains
unverified.

## A shadow across two monitors

Repeat the fractional scale check with `CACHIVACHE_TEST_SURFACE=mixed`.
Keep `--virtual-monitor=1920x1200` and add `--virtual-monitor=1280x960`
after it. In the same disposable configuration above, insert the
following element just before `</configuration>`.

```xml
    <logicalmonitor>
      <x>1536</x><y>0</y><scale>1</scale>
      <monitor>
        <monitorspec>
          <connector>Meta-1</connector><vendor>MetaVendor</vendor>
          <product>MetaVirtualMonitor</product><serial>0x01</serial>
        </monitorspec>
        <mode><width>1280</width><height>960</height><rate>60</rate></mode>
      </monitor>
    </logicalmonitor>
```

Look for `Mixed check passed`. The focused window's frame stays on
the right display at 100%. Its buffer extends 15 logical pixels onto
the left display at 125%. A 35-pixel overlap also moved part of the
frame onto the left display with the narrower shadow on GTK 4.22.4.
The fixture first checks that an unspecified placement follows focus,
then cancels that plan without revealing it.

An explicit request on the left must leave eight logical pixels between
the label and the neighbouring shadow. The fixture observes paints on
the left display. Moving the window one logical pixel closer must hide
the label by the first affected paint. Restoring the gap must leave it
hidden, with focus on the right and no extra window mapped.
