# Cachivache desktop app (Linux, GNOME)

One app that runs everything: click **Cachivache** in the app grid (or on the
desktop) and it starts local speech to text, the brain and the voice client,
puts an icon in the top bar, and opens a small status window. Closing the
window keeps it running in the top bar. **Quit** stops everything it started.

```bash
clients/linux/desktop/install.sh            # app grid + desktop icon + settings
clients/linux/desktop/install.sh --uninstall
```

## What you see

- **Top bar icon** (Ubuntu's AppIndicator extension, on by default): the icon
  changes with the state (starting, ready, listening, working, paused, needs
  attention). Its menu shows the state and the last request, and has Show results,
  Show status, Pause/Resume listening, Restart, API keys…, Open logs folder,
  Start at login and Quit.
- **Status window** (GTK 4 + libadwaita): the state at a glance, the last
  requests with their times, and the state of each part.
- **Needs attention** in the top bar when a service fails. Open the
  menu or status window for the reason. Failures and retries stay quiet,
  even when the panel has no indicator host. You can still open
  Cachivache from the app grid. If the service configuration cannot
  load, Start, Restart and Open logs folder are unavailable until you
  fix the configuration and relaunch. On systems without GTK, explicitly
  asking for status still shows a notification.

### Viewing results

A card arriving in the background leaves your current window alone.
A solid dot at the upper right of the top bar icon means you have unread
results. The menu shows the count, for example **Show results (2)**.
An updating answer counts once. A card counts as read when at least half
its heading appears in the Results view. Cards hidden behind a notice or
below the visible area stay unread. When the last one is read, the dot
disappears and the menu says **Show results**. This row stays enabled
until the last card goes away.

Choose **Show results** to go straight to the cards or **Show status**
to see recent requests and service details. Switching keeps the cards.
Without a top bar menu, open Cachivache and select **Results** in its
header. Select **Results** again to return to status. Closing
the window while viewing results dismisses them. A capture mask hides
the window and clears the cards, including any provider notice. Replayed
cards never bring the window forward.

The first result of a spoken request can show Results once, including
an answer, weather, shopping, camera, studio or try-on notice. The brain
must mark the result for the same live request (#720). Without that mark
the result stays available through the menu. Working alone never opens
a window or marks results available. An update cannot repeat the request.
GTK shows the shared window without requesting activation. Until the
Shell extension is available, GNOME controls both placement and focus.

**Move always-on-top windows away from Results before asking for a
photo or a live try-on.** GTK can confirm a notice while another
window hides the text. The camera may start or a photo may go to
the provider even if you never see the notice.

For a live try-on, open **Results** within 30 seconds (or the remaining
task time, if shorter). Dismiss the request before the provider check
completes or leave Results closed until the request expires to cancel
the upload.

When Results opens, the desktop
waits for the window to map and GTK to lay out the view at its current
size. A reopened window can still have its previous dimensions until
that point. WebKit checks the whole provider line or camera instructions
on two consecutive animation frames. Before confirming, the desktop
checks the window again and waits for GTK’s frame clock to advance.

On Wayland, if the notice arrives while another app has focus, look
for **Click to continue** in the title bar. Click that title or switch
to Cachivache with Alt+Tab. The first visibility checks start when
Results becomes active. Cachivache never asks for focus or extends
the wait. You have up to 30 seconds for camera instructions or a
provider notice, less if the task expires sooner.

Close the **Menu** in the title bar to see the whole notice. If a
request arrived with the menu open, the checks start after it closes,
within the same deadline. Opening the menu during a check interrupts
it. Dismiss the notice and repeat the request in that case.

Keep Results active and visible during the checks. Even a window
with just its title bar showing can get frames. Both GTK ticks must
see Results as active. If the final check fails or stalls for a
second, switching back cannot revive it. Dismiss and repeat the
request. If the visibility wait expires, the camera stays off or the
photo stays local. The app reports that it could not show the camera
instructions or where the photo would go.
Reading the heading alone cannot confirm either notice.

This applies to cards received by the desktop renderer. It does not
control browser launches, notification fallbacks or where GNOME places
the status window you open.

The status window follows GNOME’s light, dark and high-contrast settings.
These captures use sample requests and the Cachivache icons from [#271](https://github.com/sergiopesch/cachivache/pull/271).

<p>
  <img src="../../../assets/linux/status/light.png" width="312" alt="Cachivache ready in light mode, with two recent requests and three running services">
  <img src="../../../assets/linux/status/dark.png" width="312" alt="Cachivache ready in dark mode, with the Pause listening button">
</p>

## How it works

| File | What |
| --- | --- |
| `cachivache-app` | launcher; runs the system Python (`/usr/bin/python3`), which has GNOME's PyGObject |
| `cachivache_desktop/services.py` | starts the parts in order (speech to text, brain, voice client), waits for each port, logs to `~/.local/state/cachivache/logs/`, retries a crashed client, stops only what it started |
| `cachivache_desktop/state.py` | reads the voice client's lines into a state (the tests pin the client's wording) |
| `cachivache_desktop/tray.py` | the top bar icon over D-Bus (StatusNotifierItem + DBusMenu) with Gio only, so no AppIndicator typelib or GTK 3 is needed |
| `cachivache_desktop/window.py` | the status window |
| `install.sh` | copies the app to `~/.local/share/cachivache/app/`, installs icons and the app entry, writes `~/.config/cachivache/app.toml` once |

- **Settings** (`~/.config/cachivache/app.toml`): each part is a plain command
  with an optional loopback port. A port that is already answering is used as
  it is and left running on Quit. `install.sh` reads `CACHIVACHE_BRAIN_ARGS`,
  `CACHIVACHE_BRAIN_PORT` and `CACHIVACHE_WHISPER_{SERVER,MODEL,PORT}` for the first write.
- **Safe by default**: local Whisper is required (the installer stops without
  it), the client runs `--mode dry-run` unless `CACHIVACHE_MODE=background`, and
  the brain's per-turn run logs (which include what was said) are off unless
  `CACHIVACHE_RUNS_DIR` is set.
- **App id** `io.github.sergiopesch.Cachivache`: the same id the voice client
  registers with GNOME's portals, so the stop and talk shortcuts GNOME saved
  stay with the app. The installer keeps a previous entry it did not write as
  `….desktop.before-app`.
- **Privacy**: the client log keeps only its own fixed status lines (everything
  else becomes `<N words, not kept>`); other logs lose quoted text and anything
  after "heard". Both unless
  `keep_transcripts = true`. API keys stay in the keyring (`scripts/linux/keys.sh`).
- **Request order**. The desktop sets `CACHIVACHE_ORDERED_OUTPUT=1` for
  its voice client. That client writes one tagged line per result on the
  same pipe as its status updates. The reader treats those lines as
  private output before logging, so a stopped request stays in order
  with its completion. Speech errors stay on one line so words quoted
  in an error cannot create extra turns. Standalone use keeps the
  usual two streams.
  Rebuild the Linux client as well as updating the desktop app to get
  the ordering fix. Older clients still work with the two readers.
- **Icons**: the installer uses the complete theme in
  `assets/linux/icons/`. The standalone package carries the same SVGs in `icons/`.
  If the desktop theme lacks the logo or a status icon, the window also
  searches that folder. A complete installed theme keeps its own icons.
  The tray gives Ubuntu AppIndicators the directory containing the status
  SVGs directly. A custom theme root without an index can leave the top
  bar icon blank even when the status window shows it correctly.

## Tests

- `tests/test_desktop_app.py` (any Python): line parsing, settings, menu, and
  the supervisor with fake services.
- `clients/linux/desktop/tests/tray_dbus.py` and `app_e2e.py` (system Python
  with PyGObject, private session bus): a fake top bar takes the icon, reads the
  menu and clicks Pause, Resume, Start at login and Quit. The tray test also
  caches the attention icon separately. It checks that an error replaces the
  muted icon, recovery restores the ready icon and repeated updates send no
  duplicate icon signals. Both tests run in the Linux end-to-end job.
  Run `app_e2e.py` under Xvfb when GTK 4 and libadwaita are available.
  Each run checks its own client processes across Pause and Quit. Its
  fake services also exit if the test process disappears. The test
  uses a temporary home and checks that Quit removes its launch token.
  A separate replay holds callbacks while the page and its link are
  replaced. Old cards, capture masks and disconnects must leave the
  new page alone. Only its own link can confirm a new mask.

  To test passive delivery, explicit reveal, provider acknowledgement,
  masking and closing with synthetic results, run from the project root
  with WebKitGTK 6.0 on an isolated display.

  ```sh
  PYTHONPATH=clients/linux/desktop xvfb-run -a dbus-run-session -- /usr/bin/python3 assets/linux/stage/check_quiet.py
  ```

  With WebKitGTK 6.0 installed, run the following check from the repository
  root. It opens three answers from the tray, dismissing the first two.
  The window must map directly on Results each time. Switching to Status
  and back must reuse the visible window. Quit must release the window,
  WebView, ephemeral session and web context before returning.

  ```sh
  xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/app_e2e.py --check-stage
  ```

### Notice visibility on Wayland

Run from the repository root with WebKitGTK 6.0 and the
[headless Shell prerequisites](shell/README.md#headless-wayland-check)
in a disposable cloud session. Only the local test callback receives
confirmations. The fixture never starts a camera or contacts a provider.

```sh
bwrap --ro-bind / / --tmpfs /tmp --tmpfs /run --dev /dev --proc /proc \
  --unshare-net --unshare-pid --die-with-parent \
  env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/tmp/home XDG_RUNTIME_DIR=/tmp/run \
  GSETTINGS_BACKEND=memory GDK_BACKEND=wayland GSK_RENDERER=cairo \
  LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none XDG_SESSION_TYPE=wayland \
  WEBKIT_DISABLE_DMABUF_RENDERER=1 sh -es <<'SH'
mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR"
timeout -k 3 140 dbus-run-session -- sh -ec '
  export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
  gnome-shell --headless --no-x11 --virtual-monitor=1366x960 \
    --wayland-display=cv-target-test >/tmp/shell.log 2>&1 &
  pid=$!
  export WAYLAND_DISPLAY=/tmp/run/cv-target-test
  for i in $(seq 1 50); do test -S "$WAYLAND_DISPLAY" && break; sleep .1; done
  # Leave the private Shell startup overview so Results can be active.
  gdbus wait --session --timeout 10 org.gnome.Shell
  overview() {
    gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
      --method org.freedesktop.DBus.Properties.Get org.gnome.Shell OverviewActive
  }
  for i in $(seq 1 100); do overview 2>/dev/null | grep -q true && break; sleep .1; done
  gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive "<false>"
  for i in $(seq 1 50); do overview | grep -q false && break; sleep .1; done
  /usr/bin/python3 clients/linux/desktop/tests/notice_map.py
  kill "$pid"
  wait "$pid" || :
'
SH
```

The fixture alternates which notice goes first in 20 pairs. Each line
gives the kind, pair and microseconds from delivery to confirmation
(zero for a miss). It also checks a withdrawn notice and a clipped one.
For a baseline, run the same test file with the desktop package and
stage assets from 677f72ed. The final assertion fails on any miss.

| Private Shell | Confirmed before → after | Median / p95 before (ms) | Median / p95 after (ms) |
| --- | --- | --- | --- |
| 48.7 | 27/40 → 40/40 | 24.06 / 35.00 | 44.69 / 124.34 |
| 50.2 | 25/40 → 40/40 | 23.88 / 36.25 | 44.48 / 63.39 |

Waiting for mapping increased confirmation time. Timings include only
successful callbacks and use nearest-rank p95. They exclude the missed
requests that could otherwise time out. This measures the software
checks only. Actual display timing and occlusion remain unverified.

#### Timing the first notice

The 40-notice loop above opens a new GTK window only once. To isolate
that cost, keep the same private Shell running and start a fresh app
for each measurement. In the command above change the timeout to
240 seconds and replace the Python invocation with this loop.

```sh
  for i in $(seq 1 20); do
    for kind in tryon camera; do
      for flag in $((i%2)) $((1-i%2)); do
        opt=""
        if [ "$flag" = 1 ]; then opt=--prepare; fi
        /usr/bin/python3 clients/linux/desktop/tests/notice_map.py --first-open "$kind" $opt
      done
    done
  done
```

Each pair compares the usual on-demand window (`cold`) with a test
that constructs it on the GTK idle loop while WebKit loads (`prepared`).
The prepared window must still be hidden and have no native surface
when the stage is ready. Both runs check the second notice, withdrawal
and clipping too. Expect 80 lines starting with `first` and 80 successful
`2/2 confirmed` checks. Compare only the first notice in each app.

- `ready_us` measures stage construction through page load.
- `map_us` starts when GTK submits the requested card and ends when
  GTK sees the mapped view and native surface.
- `after_map_us` runs from that point through the confirmation callback.
  It includes layout and any wait for a usable viewport.
- `total_us` covers both intervals and excludes setup. All four use
  the host monotonic clock. The fixture checks software callbacks only.

Before the layout change on 20 Dec 2026, all 80 pairs confirmed
in one private GNOME 48.7 session with software rendering. No withdrawn or clipped
notice confirmed. Each row gives median / nearest-rank p95 in ms
for 20 fresh apps. The first app ran while Shell was starting.

| First notice | Window | Stage ready | To map | After map | To confirmation |
| --- | --- | --- | --- | --- | --- |
| Try-on | Cold | 379.14 / 470.37 | 55.88 / 81.85 | 36.07 / 64.12 | 95.00 / 124.78 |
| Try-on | Prepared | 400.21 / 469.09 | 38.66 / 99.30 | 55.60 / 62.70 | 94.37 / 150.56 |
| Camera | Cold | 396.05 / 442.71 | 60.55 / 71.39 | 35.07 / 61.67 | 97.39 / 119.06 |
| Camera | Prepared | 397.56 / 501.85 | 37.43 / 59.51 | 59.19 / 94.41 | 96.28 / 155.04 |

Keep the window on demand. Earlier construction saved about 20 ms
to mapping but added about as much after it. The camera's median
WebKit `first_callback` stayed at 81 ms with either setup and its
median `frame_gap` stayed at 8 ms. These intervals start inside
WebKit and overlap the host timings.

A separate diagnostic run used the same loop for 10 rounds with
temporary `performance.now()` marks at `startNoticePaint`, the resize
that released `sizedPaint` and the first animation callback. All 40
first opens waited for a nonzero viewport. The wait was 22.5 / 27 ms
on demand and 15 / 29 ms prepared (median / p95). From resize to the
first callback took 0 / 1 ms in both groups at millisecond precision.
This run shared CPU with the offline suite. Use it to locate the wait,
and use the isolated runs above for the comparison.

#### Reopening at a different height

A mapped WebView can still have its last allocation. In the private
Wayland command above, append `--resize direct` to the Python invocation.
Repeat with `--resize late`. In the direct test the requested notice
opens Results. In the late test an answer opens Results and the main
loop delivers the notice immediately after mapping. Only the answer
carries a request to open the window in that case.

Each test alternates 20 tall (480 × 680) and 20 short (480 × 235)
windows, changing the default size while hidden. The two kinds trade
places each round. Expect 20 tall confirmations, zero short confirmations
and zero replies at the wrong height. The `resize` lines give the notice,
requested size, actual view height and microseconds through processing
the paint reply, including cases that correctly withheld confirmation.
The test also checks withdrawal and a clipped replacement.

We ran four rounds per mode and revision on private GNOME 48.7 with a
1366 × 960 software display. Use this fixture with the desktop package
from e01bec9e for the baseline. Alternate which revision goes first.
Some rounds shared CPU with the offline suite. Times are median /
nearest-rank p95 in ms across all 160 replies per row, from submitting
the notice (direct) or initial answer (late).

| Mode | GTK waits for layout | Tall confirmed | Short confirmed | Wrong height | Reply time (ms) |
| --- | --- | --- | --- | --- | --- |
| Direct | No | 40/80 | 3/80 | 3 | 40.01 / 137.12 |
| Direct | Yes | 80/80 | 0/80 | 0 | 53.97 / 176.31 |
| Late | No | 8/80 | 4/80 | 8 | 45.19 / 117.22 |
| Late | Yes | 80/80 | 0/80 | 0 | 57.71 / 136.79 |

Waiting for layout costs about one frame at the median. All seven
unexpected confirmations were synthetic camera notices. A reply can
reach GTK after the height has changed even if WebKit sampled the old
size. Keep both visibility checks and the final native mapping check.

#### Switching from Status to Results

In the [private Wayland check](#notice-visibility-on-wayland), append
`--switch button` to the Python invocation. Repeat with `--switch tray`.
The first uses the window's Results toggle. The second calls the app's
Show results and Show status actions directly. Neither injects input.

Keep Status open while changing the window height. The test waits for
Status to resize, delivers a synthetic notice without a reveal request,
then checks that Results is still hidden. Each pair starts by opening
and leaving Results in the same turn and withdrawing that notice before
paint. The next notice reuses its ID with a fresh token. Only the tall
notice should confirm. Switching must reuse the mapped window throughout.

On a 1366 × 960 software display with GNOME 48.7, we ran two rounds per
control, reversing revision order in round two. Use the same fixture
with `stage_window.py` from e01bec9e to reproduce the failures before
#906. Each row covers 40 tall and 40 short switches. The `resize` lines
time the action through the paint reply, including withheld confirmations.
Times are median / nearest-rank p95 in ms.

| Control | GTK waits for layout | Tall confirmed | Short confirmed | Wrong height | Reply time (ms) |
| --- | --- | --- | --- | --- | --- |
| Button | No | 12/40 | 10/40 | 32 | 18.92 / 26.73 |
| Button | Yes | 40/40 | 0/40 | 0 | 48.14 / 59.30 |
| Tray action | No | 28/40 | 27/40 | 57 | 18.11 / 30.91 |
| Tray action | Yes | 40/40 | 0/40 | 0 | 48.91 / 65.90 |

The old code sometimes replied before the WebView had any height.
In one tray run, all 40 replies arrived at height zero. With #906,
all 80 interrupted notices stayed silent. The first timed switch in
each fresh session took 442–686 ms. In a separate timing check, the
delay was mostly between mapping the WebView and GTK layout.

To isolate that interval, we used a disposable copy of `--switch button`
with one pair per fresh session. We timed the first tall try-on from
the toggle to confirmation and recorded the existing map timestamp and
entry to `_laid_out` with the same monotonic clock. We alternated run
order for 20 pairs of sessions during the offline suite. In half the
sessions we let Status run for one second after its surface mapped,
before the test and its timer started.

| When the test starts | Map to layout, median / p95 (ms) | Toggle to confirmation, median / p95 (ms) |
| --- | --- | --- |
| Immediately | 484.11 / 681.43 | 526.05 / 730.07 |
| After one second on Status | 6.01 / 10.18 | 38.03 / 44.43 |

All 40 tall notices confirmed. The one-second pause isolates startup costs.
It would add latency in the app. These software timings cannot establish
when the pixels appeared on a physical display.

#### Timing the first switch on a fresh desktop

Append `--first-switch button` or `--first-switch tray` to the Python
invocation in the [private Wayland check](#notice-visibility-on-wayland).
This runs one pair without opening and withdrawing a notice first.
The first switch shows a tall try-on notice. The second shows clipped
camera instructions. Expect one confirmation, none for the clipped
notice and no replies at the wrong height. The withdrawal and clipped
replacement checks still run at the end.

The `switch` line splits the first action into three intervals on GTK's
monotonic clock. `map_us` ends when the WebView and its native surface
are mapped. `layout_us` ends on entry to the existing GTK layout
callback. `after_layout_us` ends when GTK confirms the two WebKit
visibility samples. `total_us` spans the action through confirmation.
The fixture adds no frame requests. The figures below predate the
[additional GTK check](#minimising-results) on confirmations.

On private GNOME 48.7 with software rendering at 1366 × 960, we
ran 20 rounds with the button, partly alongside the offline suite.
Each app started in a fresh process with its own home. Times are
median / nearest-rank p95 in ms, calculated separately per column.

| First switch in each app | To map | Map to layout | After layout | Total |
| --- | --- | --- | --- | --- |
| First app on a fresh Shell | 0.70 / 0.92 | 439.91 / 571.24 | 44.05 / 48.71 | 483.76 / 615.15 |
| Second app on that Shell | 0.65 / 1.04 | 22.89 / 33.02 | 50.57 / 72.36 | 75.97 / 91.15 |
| New Shell, empty Mesa cache | 0.66 / 0.85 | 475.97 / 650.96 | 40.69 / 46.64 | 533.92 / 697.12 |
| New Shell, reused Mesa cache | 0.63 / 0.94 | 119.46 / 152.86 | 30.63 / 39.90 | 152.06 / 184.46 |

To reproduce a round, use one disposable sandbox with three separate
`dbus-run-session` runs. Give each a fresh `HOME` and `XDG_RUNTIME_DIR`
and use `WAYLAND_DISPLAY="$XDG_RUNTIME_DIR/cv-target-test"`. Create
two empty directories inside the sandbox's temporary filesystem.
Set `MESA_SHADER_CACHE_DIR` on the `gnome-shell` command alone.

1. Start Shell with the first directory. Run the Python command twice
   in succession, setting a new `HOME` for the second app.
2. Start two more Shell sessions, one using the same cache directory
   and one using the second, empty directory. Run the Python command
   once in each. Reverse their order every other round.

In every round, the second app reached layout sooner than the first.
Reusing only Shell's shader cache also reduced the wait in all 20
comparisons. In separate Wayland traces the first Status frame callback
arrived after the toggle and just before GTK resumed layout. These
results describe this software desktop. They do not measure physical
display time or justify skipping the layout check. For app speed work,
report the first app separately and measure the remaining time after
layout on an already running desktop.

All 80 tall notices confirmed. No clipped notices confirmed or replied
at the wrong height. Eleven WebKit shutdowns logged a closed bus.

#### Interrupted visibility checks

Run `--switch button` and `--switch tray` as above. The first three cases hold
six real WebKit replies from a tall view. Before delivering each
reply the fixture returns to Status and reopens Results at the same
size (`reopen`), shrinks Results in place (`resize`), or does both
(`both`). Each `interrupted` line should end in zero. The try-on
notice waits for its first layout. The camera notice replaces an
answer in an already open view.

Leaving Results after sampling starts cancels confirmation for that
update. A reply also cannot confirm if the view's width or height
differs from when the host requested the checks. The host still
records paint time. Leaving before layout allows the same notice
to start its checks on the next visit.

On private GNOME 48.7 at 1366 × 960 with software rendering, the
desktop package from 3f5c0a4a confirmed all 12 delayed replies.
The fix confirmed none. For the baseline, count all replies by
clearing the events after each `interrupted` line in place of the
zero-event assertion. The normal pairs still confirmed 40/40 tall
and 0/40 short notices per revision.

The table uses the 20 tall `resize` lines per control and revision,
from switching to the paint reply in ms, median / nearest-rank p95.
These figures predate the additional GTK frame check below.
Run the button first with the old package then the fix, and reverse
that order for the tray. The offline suite ran alongside part of
this check. The timings show no consistent speedup.

| Control | Before | After |
| --- | --- | --- |
| Results button | 51.32 / 63.62 | 53.33 / 65.11 |
| Tray action | 73.81 / 89.88 | 49.00 / 62.62 |

In a separate `--first-switch` experiment on the same desktop setup,
removing the outer shadows from the provider card reduced median
time after layout by 1.4 ms (button) and 0.6 ms (tray). Total p95
rose from 85.61 to 94.02 ms and 78.42 to 86.18 ms respectively.
Each control used one warm-up and 20 pairs of fresh app processes
on a running Shell, alternating revision order. We kept the shadows.

#### Minimising Results

On GNOME 48.7 Wayland, GTK reported the shared window as mapped
even when Shell marked it minimised and hid its actor. A tick could
still be queued. After a matching WebKit disclosure, the desktop now
requests a redraw on the first GTK tick and checks the window again
on the next. Ordinary cards do not wait. This checks frame progress.
It cannot prove physical visibility, detect every brief interruption
or rule out occlusion by another window.

Use the [private Wayland command](#notice-visibility-on-wayland)
with GNOME Shell 48 and its performance helper. Replace the lines
from `gnome-shell` through `wait "$pid"` with the following.

```sh
  exec gnome-shell --sm-disable --headless --no-x11 --virtual-monitor=1366x960 \
    --wayland-display=cv-target-test \
    --automation-script="$PWD/clients/linux/desktop/tests/notice_minimise.mjs"
```

Look for `Minimised and covered notice checks passed` after all three
checks. Shell minimises only the fixture process's window. The test
holds the camera reply for another 600 ms before minimising so
pending WebKit draws can finish. The try-on case
still minimises immediately. GTK delivers the held reply once the actor
is hidden. Shell checks that it stayed hidden for the test and then
restores and activates it in the private session. Only a fresh camera
or try-on notice may confirm.

In five private runs per revision (two at normal scale, three with
`GDK_SCALE=2`), 89f200eb accepted 10/10 delayed confirmations.
The new check rejected all ten and accepted ten fresh replies after restore.
To count baseline events, clear the events after each `interrupted`
line instead of asserting zero.

A 250 ms limit missed the first visible notice in four cold starts.
A one-second limit still missed two in eight sessions. The first GTK frame can
stall during Shell startup. We now wait for a layout after that frame
before starting WebKit checks on a new surface. With the one-second
limit on the subsequent frame check, the default fixture confirmed
320/320 visible notices over eight fresh sessions. Two first opens
took over a second from delivery to confirmation.

For comparison, run `--switch button` and `--switch tray` as above.
The `resize` times now include the wait for GTK on visible notices.
Each row covers 20 tall notices per revision, median / nearest-rank
p95 in ms, software rendering at 1366 × 960. These runs overlapped
other offline tests. Both controls took longer to confirm.

| Control | 89f200eb | With frame check |
| --- | --- | --- |
| Results button | 87.53 / 260.01 | 117.20 / 346.13 |
| Tray action | 62.32 / 96.45 | 103.76 / 179.59 |

Two more cases in each `--switch` run leave Results (`leave`) or
replace the notice (`replace`) after WebKit replies but before GTK
confirms. Only the fresh token should succeed. Omit these cases
when running the fixture against 89f200eb.

#### Covering Results with another window

The [minimise test](#minimising-results) also runs both notices behind
an opaque, maximised GNOME performance helper window. Results stays
mapped. Shell checks that the helper has focus, sits above Results at
full opacity and scale, and contains the entire Results frame. It
checks before releasing the delayed reply, after each Shell paint and
before removing the helper. The test waits 1.2 seconds under cover,
past the one-second confirmation deadline. Look for both
`interrupted cover camera 0` and `interrupted cover tryon 0`. Each
fresh notice must confirm once the helper is gone.

We ran five sessions per build and renderer on private GNOME 48.7
Wayland at 1366 × 960. Cairo and the default GL renderer both used
software rendering. We ran twice with `GDK_SCALE=1` and three times with
`GDK_SCALE=2`. To count stale replies in a disposable baseline, add
`if hidden: events.clear()` after the `interrupted` print. With
`stage_window.py` from 89f200eb, 20/20 late replies confirmed under
cover. At 8f2e9b07, 0/20 confirmed and all 20 fresh notices succeeded.
As controls, a 160 × 120 helper failed the initial check and making the
helper transparent for 500 ms during the wait failed the paint check.

This covers sustained, complete obstruction on that compositor. A
partially covered window can still get frames. This test cannot tell
whether a person saw the notice.

#### Covering the disclosure while leaving the title bar exposed

Run [Minimising Results](#minimising-results) with Cairo and repeat
without `GSK_RENDERER=cairo` for the default renderer. The last two
cases move the opaque helper over all but the top 30 logical pixels
of Results. GTK checks that the WebView starts below that strip.
Shell checks the stacking order, focus and coverage before and
throughout the delayed reply. Look for `interrupted partial camera 0`
and `interrupted partial tryon 0`. The helper is removed before each
fresh notice, which must confirm.

On GNOME 48.7 Wayland, the exposed strip let GTK advance frames
while the instructions or provider line were hidden. The desktop
now requires `Gdk.ToplevelState.FOCUSED` on both confirmation ticks.
This checks compositor activation without requesting focus. It can
reject a visible inactive window and cannot detect every overlay
that leaves Results active. X11 keeps the previous frame checks
because it can run without a window manager.

In five sessions per renderer and build (twice with `GDK_SCALE=1`
and three times with `GDK_SCALE=2`), c997ce64 confirmed 20/20
partially covered notices. The activation check confirmed 0/20.
Both builds rejected all 20 minimised and all 20 fully covered
notices and accepted all 60 fresh replies. For the comparison,
use the same fixture with `stage_window.py` from c997ce64 and
clear `events` after printing each partial count in that baseline.

For active windows, run [the redraw test](#timing-the-notice-redraw)
after leaving the private Shell startup overview as in the Wayland
command. At 1366 × 960 with software Cairo, all 320 switches confirmed.
Each cell shows median / nearest-rank p95 in ms from switch to
confirmation, 80 switches across two sessions in opposite build order.
These runs overlapped the offline suite. The small differences
can reflect scheduling noise.

| Control | c997ce64 | With activation check |
| --- | --- | --- |
| Button | 48.35 / 64.85 | 48.37 / 62.05 |
| Tray | 51.51 / 66.20 | 53.09 / 65.83 |

#### A spoken request while another app has focus

Run [Minimising Results](#minimising-results) with `NOTICE_FOCUS=1`
next to `GSETTINGS_BACKEND=memory` inside the clean environment.
Look for `Revealed notice checks passed`. The private Shell focuses
a helper before each synthetic request. It waits 1.2 seconds after
Results appears, then activates Results to simulate switching back.
The app itself makes no activation request.

On GNOME 48.7 Wayland, five runs each with software Cairo and GL
at the same scales as above gave these results across both notices.

| Before the request | Confirmed before switching | Total after switching |
| --- | --- | --- |
| Hidden, GNOME activated Results on opening | 20/20 | 20/20 |
| Open behind the helper | 0/20 | 20/20 |
| Open, notice dismissed before switching | 0/20 | 0/20 |

The initial activation guard alone (fd6a6035) lost all 20 requests
to the already-open window even after switching back. For that
comparison, use its `stage_window.py`, omit the title assertions and
record the event counts without requiring a confirmation. Deferring
the first samples lets the current notice proceed after activation.
A delayed reply to an interrupted check still cannot confirm.

#### Opening the app menu over Results

Add `--menu` to the Python invocation in the
[private Wayland command](#notice-visibility-on-wayland). Repeat with
`GSK_RENDERER=gl`. Look for `Menu checks passed` and zero confirmations
in each `interrupted` and `under menu` line. The fixture opens the
shared window’s real GTK menu without selecting an action. The window
stays active. On this 480 × 680 layout the menu can overlap both the
camera instructions and the provider line.

A menu that opens and closes during a check leaves focus and size
unchanged. The host records each opening so a delayed reply cannot
pass after the menu closes. A notice that has yet to take its first
sample waits for the menu to unmap, then checks layout and focus
again. This applies even if the window is wide enough to show all the
text beside the menu. It cannot detect arbitrary external overlays.

On private GNOME 48.7 with software rendering, five runs per build and
renderer (two at scale 1, three at scale 2) gave these counts across
both notice types. For the baseline use the host from 72716e6a with
the menu exposed to the fixture. Record and clear unexpected events
and skip the new wait assertions in that disposable copy.

| When the menu opened | Confirmations on 72716e6a | With the menu check |
| --- | --- | --- |
| Before delivery, still open at 1.2 s | 40/40 | 0/40 |
| Before the delayed WebKit reply, still open | 20/20 | 0/20 |
| Opened and closed before the delayed reply | 20/20 | 0/20 |
| After the reply, before GTK confirmed | 20/20 | 0/20 |

With the check, closing the menu let all 20 waiting notices confirm
once. All 20 withdrawn notices stayed silent. All 60 fresh notices
after interruptions confirmed.

#### An always-on-top window over active Results

Run [Minimising Results](#minimising-results) with `NOTICE_ABOVE=1`
beside `GSETTINGS_BACKEND=memory` inside the clean environment. Leave
`NOTICE_FOCUS` unset. Try `GDK_SCALE=1` and `GDK_SCALE=2`, then omit
`GSK_RENDERER=cairo` and repeat with the default renderer.

Shell pins an opaque helper beside Results. Once WebKit replies, Shell
moves the helper over the entire view, leaving 30 logical pixels of
title bar exposed. Results must keep focus. The fixture releases the
held reply under cover, then sends a new notice under the same cover.
It waits 1.2 seconds for each. A final `1` on a `pinned delayed` or
`pinned new` line means GTK confirmed while the notice was hidden.
These counts measure the gap. Only synthetic callbacks run.

On private GNOME 48.7 Wayland at 1366 × 960, GTK confirmed 20/20
delayed replies and 20/20 new notices under cover, split equally
between camera and try-on. We ran twice at scale 1 and three times at
scale 2 per software renderer (Cairo and GL). All 20 fresh notices
confirmed after the helper closed.

`Shell rejected both pinned overlaps` means the separate placement
prototype withdrew each plan by the first fully covered paint and
refused new plans under cover. Only a fresh plan worked after uncovering.
The prototype sends no withdrawal to GTK. It does not protect live
requests.

#### Rechecking a queued notice with Shell

Repeat the [pinned window test](#an-always-on-top-window-over-active-results)
with `NOTICE_GUARD=1` in place of `NOTICE_ABOVE=1`. This test adds a
decision **after** the desktop's synthetic callback. It does not
change the installed app.

Before sending a notice to WebKit, the fixture asks Shell to watch
the Results window. It releases the WebKit reply while Results is
clear, then pauses GTK with the frame check queued. Shell moves the
helper over Results and cancels the plan by the first covered paint.
GTK receives no cancellation signal. When it resumes and reports the
notice shown, the fixture asks Shell to recheck the original plan
once. Only a matching positive reply counts. The sequence numbers
belong to this child process and carry no card content.

Each `guard` line ends in the decision for one synthetic callback.
We ran five sessions per software renderer on private GNOME 48.7
at 1366 × 960, twice at scale 1 and three times at scale 2.
Each session tested both camera and try-on.

| Case | Accepted after the Shell check |
| --- | --- |
| `queued` before overlap | 0/20 |
| `covered` from the start | 0/20 |
| `fresh` after uncovering | 20/20 |
| `stale` positive reply from the previous request | 0/20 |
| `drop` with no reply for 500 ms | 0/20 |

Retries of both the withdrawn and successful requests must fail.
The waits and fault injection are confined to the private pipes.
A live implementation still needs to authenticate the peer, keep
the original deadline and handle Stop or another obstruction while
a positive reply is in flight. A placement reply alone cannot
authorize a camera or upload.

#### Withdrawing a reply already in the pipe

Repeat the [pinned window test](#an-always-on-top-window-over-active-results)
with `NOTICE_RETURN=camera` and then `NOTICE_RETURN=tryon` in place of
`NOTICE_ABOVE=1`. Leave the other notice flags unset. Look for
`Notice delivery checks passed` in each session.

Shell writes a positive reply while the synthetic notice is clear.
GTK leaves it unread. In the last case, Shell pins the helper over
the view and closes its only writer when the plan is withdrawn.
Linux still delivers the positive line. The [receipt](shell/notice_receipt.py)
checks the local notice, polls for a closed pipe and enforces the
original test deadline. It consumes the reply once. The fixture
checks that focus, size, card and deadline still match in this case,
so none of those checks can explain the refusal.

On private GNOME 48.7 at 1366 × 960 we ran each notice twice at
scale 1 and three times at scale 2 per software renderer (Cairo and
GL). Only `delivery ... fresh 1` should end in one.

| Change before consuming the reply | Accepted |
| --- | --- |
| Switch away from Results and back | 0/20 |
| Replace the notice under the same card ID | 0/20 |
| Clear the view as on disconnect | 0/20 |
| Wait out the fixture's one-second budget | 0/20 |
| Keep the original view clear | 20/20 |
| Cover the view while Results keeps focus | 0/20 |

Omitting only the pipe poll let both covered notices through in
two control runs. This experiment covers withdrawal **before** the
poll. A later obstruction can still race delivery. The pipes belong
to the private test. The installed app has no authenticated Shell
guard and still needs the precautions above.

#### Checking the notice launcher

The same `NOTICE_RETURN` runs now use one private pipe per launch.
Shell checks the direct child's PID and app name ownership on the
test bus. It matches the exact Wayland window on each request. GTK
checks its parent's PID and the fresh challenge on the launch path
with [RevealSender](shell/reveal_sender.py). This assumes a trusted
launcher. A PID alone cannot establish trust in an extension.

After startup the pipe carries only numbered replies. Test controls
use unicast signals. GTK reserves the receipt before sampling. When
the reply is readable it asks the bus again for the PID of that
unique launcher connection, asynchronously. GTK checks the binding
before the nonblocking read and after the local visibility check.
The original deadline still applies. Stop, Mask, a newer
request or losing the binding invalidates the receipt. Closing the
writer retires the whole pipe.

Run `/usr/bin/python3 clients/linux/desktop/tests/reveal_dbus.py`
from the repository root. Look for `Notice checks passed`. With
the writer still open, the test disconnects the launch peer and
starts the check before GTK processes the notification. Relying on
the cached binding accepted 20/20 old replies. Repeating the PID
lookup accepted 0/20. On replacement, all 20 old replies stayed
unread and each new reply worked once.

Loss after the bus answers and cover after the last pipe poll can
still race confirmation. This test grants no camera or upload
permission. Live protection remains open (#926).

#### Withdrawing after GTK accepts the reply

Add `NOTICE_COMMIT=1` to each [notice delivery run](#withdrawing-a-reply-already-in-the-pipe)
with `NOTICE_RETURN=camera` or `NOTICE_RETURN=tryon`. Run only in
the private Shell. Look for `Notice delivery checks passed`.

Here a `delivery` line ending in one means that **all** GTK checks,
including the pipe poll, already passed. The fixture pauses before
the simulated confirmation. In the overlap case Shell moves an opaque
window over the notice and paints it while Results keeps focus. GTK
still considers the original notice current. The fixture fails if
the deadline could account for the refusal.

A `final` line reports what Shell actually recorded. The
[one-use check](shell/notice_commit.mjs) runs on the compositor
thread. It checks the original window, plan and absolute deadline
and records the number in memory in the same turn. The return
signal only reports the test outcome. No card contents leave GTK.

On headless GNOME 48.7 at 1366 × 960 we ran each notice twice at
scale 1 and three times at scale 2 per software renderer (Cairo and GL).

| After GTK accepted | Recorded by Shell |
| --- | --- |
| Still clear and on time | 20/20 |
| Past the original deadline | 0/20 |
| Covered while Results kept focus | 0/20 |
| Replay of any of these requests | 0/60 |

Removing the plan check let both covered notices through. Removing
the deadline check let both late notices through.

This experiment ends at that local record. Forwarding a positive
result to the brain would introduce another delay. The installed
desktop still sends `shown` directly through `StageLink`. A live
design must bind the decision to the same card update and launch,
preserve the brain's deadline and handle cancellation in transit.
Keep always-on-top windows clear of notices (#926).

#### Checking confirmations on the stage socket

The brain accepts `shown` only from a connection that received the
original camera instructions or try-on disclosure. A window joining
later can display the card, but the replay omits `data.ack`. Masking
also invalidates replies already in transit, even after Results returns.

When the camera or try-on job starts, the brain checks the same
card update, the confirming connection and the original deadline
again. It consumes the reply once. If interrupted, make a fresh
request with Results unobstructed.

Run from the repository root with synthetic data and fake providers.

```sh
.venv/bin/python -m pytest -q tests/test_stage.py tests/test_studio_session.py tests/test_tryon_session.py
```

These tests use a private Unix socket. They cover late connections,
replacement, masking, expiry and cancellation, including disconnect
or clearing the card while the brain sends the task label. The hub
can only act on disconnects it has observed. It still relies on GTK
for visibility. A pinned window can hide a notice without taking
focus (#926).

#### A new request before a notice is confirmed

Clearing or replacing a pending camera or try-on card ends its wait
immediately. A late paint reply cannot confirm the next update, even
if it has the same card ID. If the deadline fires first, the old
request can post a timeout warning only when it still owns the notice
at dismissal. A current notice with no reply still times out normally.

Run the [stage socket tests](#checking-confirmations-on-the-stage-socket)
with `-k 'superseded or new_notice'`. They cover replacement before
and after confirmation, a delayed reply and clearing at timeout.
On `890252f6`, four synthetic sessions showed a stale warning after
the next answer. All four now leave the answer alone.

For a timing check, use one private socket per build. Publish a
synthetic notice, read it without replying and start a 200 ms test
wait. Measure from calling `StageHub.clear()` until the waiting
task resumes. Alternate build order across 20 pairs per kind.

| Hub wait, median / p95 in ms | 890252f6 | With immediate retirement |
| --- | --- | --- |
| Camera | 200.503 / 204.377 | 0.040 / 0.100 |
| Try-on | 200.458 / 203.613 | 0.033 / 0.058 |

These times cover the offline hub only. The live deadlines and
GTK visibility checks are unchanged. Pinned overlap remains open
under #926.

#### Covering a notice after the socket reply

In the [private Shell fixture](#minimising-results), run with
`NOTICE_JOB=1` and `NOTICE_RETURN=camera`, then `NOTICE_RETURN=tryon`.
Leave other notice flags unset. Use Python 3.11 or later. Expect
four `job` lines and `Notice delivery checks passed`.

The [test](tests/notice_job.py) publishes a synthetic card through
`StageHub`. The desktop's `StageLink` receives it, GTK paints it,
Shell records the clear view and the desktop sends `shown`. Only
after the hub has heard that reply does the test interrupt the job.

The first number on each `job` line is the socket decision. The second
also requires a distinct `job` line from Shell on the private pipe.
The earlier `clear` line cannot substitute for it. Covering Results
closes the writer on the first covered paint. The test verifies that
the positive record is still buffered, uncovers Results and checks
again with focus unchanged and time left on the original clock.

| At simulated job start | Socket alone | With final pipe check |
| --- | --- | --- |
| Clear throughout | 20/20 | 20/20 |
| Shell recorded but withheld the job line | 20/20 | 0/20 |
| Deadline passed | 0/20 | 0/20 |
| Covered and uncovered | 20/20 | 0/20 |

Each row combines camera and try-on on private GNOME 48.7 at
1366 × 960. For each kind and renderer (Cairo and GL), run twice
at scale 1 and three times at scale 2. Removing the pipe poll
allowed both interrupted notices through in a control run.

**Offline only.** GTK and the hub share a process in this test.
The final decision is a boolean. No camera or provider runs.
The installed brain has no such pipe. A separate process needs
its own trusted reader bound to the same launch and update.
A poll also cannot rule out coverage after the check. Keep pinned
windows clear of Results (#926).

#### Checking a notice in a separate hub process

Repeat the [private Shell test](#covering-a-notice-after-the-socket-reply)
with `NOTICE_JOB=process` instead of `1`. Run each notice kind twice
at scale 1 and three times at scale 2, first with Cairo and then
with the default renderer. Verify the `renderer` lines. Expect eight
`process` lines per run and `Notice delivery checks passed`.

Shell launches a [separate stage hub](tests/notice_process.py) for
each synthetic update. Only that child reads its job pipe. The GTK
process receives the card over a temporary Unix socket and replies
through StageLink. Shell waits for the hub to receive `shown` before
the interruption. A separate control message releases the waiting
child even if the writer has gone away. The child asks the bus for the launcher's
process ID again, checks the original socket and deadline and reads
the one-use job record. No camera or provider is involved.

The four numbers after `result` report whether the socket check passed,
the launcher matched, bytes remained after the writer closed and
the simulated job started. For example, after cover and uncover,
`1 1 1 0` means the socket and launcher were still valid but the
buffered reply could no longer start work.

| Private GNOME 48.7, Cairo and GL | Camera starts | Try-on starts |
| --- | --- | --- |
| Fresh at the beginning and end | 20/20 | 20/20 |
| Missing or stale record | 0/20 | 0/20 |
| Expired | 0/10 | 0/10 |
| Covered and uncovered while focused | 0/10 | 0/10 |
| GTK bus identity supplied in place of Shell | 0/10 | 0/10 |
| Writer lost with the view still clear | 0/10 | 0/10 |

In separate controls for both kinds, skipping the pipe poll allowed
the interrupted job to start. Ignoring the process ID allowed the
wrong launcher to pass.

**Offline only.** This isolates one update per process. The installed
brain stays running across requests. It still needs a trusted channel
that retires the old record on replacement or launcher loss. This
test cannot detect coverage after the final poll (#926).

#### Repeating notices on one hub

Repeat the [separate hub test](#checking-a-notice-in-a-separate-hub-process)
with `NOTICE_JOB=reuse`, `NOTICE_JOB=loss`, `NOTICE_JOB=owner` and
`NOTICE_JOB=restored`. Each run keeps one hub process, stage
connection and card ID for eight updates.
Check for eight `process` lines and `Notice delivery checks passed`.

After GTK sends `shown`, the hub cancels one request and replaces
another with an answer under the same ID. GTK holds back those
changes so its original view is still clear when the hub decides.
Both job records are queued, yet neither job may start. The test
checks that the answer survives. The hub closes the reader with
those bytes still unread before it handles the next header.

##### One pipe per notice

In each mode Shell connects to a temporary Unix socket before
giving GTK the stage address. Shell checks the
hub PID. The hub unlinks the socket and checks the peer PID and
user before each transfer. Only `process` uses the parent PID.
[The hub](shell/notice_receipt.py) keeps a nonblocking reader and
passes just the writer to Shell with `SCM_RIGHTS`. It closes its
own writer before announcing the update number. Otherwise a buffered
positive reply could still look live after Shell withdrew it.
Headers travel separately from job records.

##### Shell identity under the desktop supervisor

For repeated notices GTK starts the synthetic hub with
the desktop [supervisor](cachivache_desktop/services.py). The
supervisor owns stdin and logs stdout, so Shell sends test headers
over a second Unix socket in a temporary directory. GTK reports
the service PID and header socket to Shell. No job writer goes to GTK.

Before reading a header the hub [looks up the unique owner](shell/notice_owner.py)
of `org.gnome.Shell` on the private session bus, gets its PID and
checks the owner again. Both sockets must belong to that process
and the same user. The hub checks the original bus identities before
each writer transfer and again after GTK's reply, before job start.
The hub subscribes to `NameOwnerChanged` before the first lookup.
A GDBus message filter records any change to a watched name even
while the hub waits for GTK. The job checks this local state when
consuming the receipt. A change or failed owner check retires the
binding for good.

| Private GNOME 48.7, Cairo and GL, scales 1 and 2 | Camera starts | Try-on starts |
| --- | --- | --- |
| Fresh at launch | 40/40 | 40/40 |
| Fresh after overlap (`reuse`) | 10/10 | 10/10 |
| Fresh after stale evidence (`loss`, `owner`, `restored`) | 30/30 | 30/30 |
| Cancelled or replaced | 0/80 | 0/80 |
| Missing, stale or expired | 0/120 | 0/120 |
| Covered and uncovered (`reuse` only) | 0/10 | 0/10 |
| Launcher name gone (`loss` only) | 0/10 | 0/10 |
| New owner in the same process (`owner` only) | 0/10 | 0/10 |
| Original owner back before job start (`restored` only) | 0/10 | 0/10 |

In `reuse`, coverage closes only the seventh writer. Expect
`overlap result 1 1 1 0` then `fresh result 1 1 0 1` on the same
connection. In `loss`, Shell closes the dedicated
D-Bus connection that identified it to the hub. The pipe stays open
with a positive record and the result is `1 0 0 0`. Skipping the
identity check allowed that job to start in a separate control.

In `owner`, Shell transfers a private test alias to a second
connection in the same process. The original connection and
writer stay open. The real Shell name stays in place and the hub
checks both names. Expect `owner result 1 0 0 0`. A separate control
that checked only the PID returned `1 1 0 1` for both notice kinds.

##### Ownership changes between checks

In `restored`, wait for the hub to verify the launcher and confirm
a queued record. Shell transfers the private alias and takes it back.
The hub verifies the original owner is back on the same bus before
it tries to start the job. Expect `restored result 1 1 0 0`. The socket
and owner checks passed and the writer stayed open, yet the intervening
change invalidated the receipt. Omitting the local watch check in an
isolated control returned `1 1 0 1` for both kinds.

**Offline only.** The installed brain still lacks this channel.
The test trusts the initial Shell owner. The watch can only act on
events delivered before the local check. Coverage after the final
poll and reconnecting after ownership loss remain open (#926).

#### Binding a check at publication

For the separate process trials above, the local launcher gives
`StageHub` a `notice_check_factory`. When a publication matches a
pending paint waiter, the hub calls the factory before the first
socket write. It passes the card ID, kind, acknowledgement ID and
[local deadline](#deadline-for-each-notice). The factory creates
a [private job pipe](#transferring-the-publication-identity)
on demand. It receives no card contents. No stage message can
supply or override the check.

Reservation must be synchronous and nonblocking. The launcher owns
the pipe and closes it even on cancellation. The hub still sends
the disclosure if reservation fails, but refuses to start the job.
A repeated publication without a new waiter cannot reserve again.
The existing deadline and the final read in `take_shown` still apply.

Run the offline session tests from the repository root.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py \
  -k 'session_spends or failed_reservation'
```

The tests send “take my picture” and “try it on” through real sessions
with a synthetic stage on a Unix socket. After its paint reply, the
test queues a job record during the session label. Only a fresh
record started the fake camera or provider. Closing the writer,
delivering a simulated Shell owner change, a stale record, expiry,
a missing reservation and a launcher exception each prevented both
starts. A failed reservation also refused a late manual override.
In a separate control that made the check optional on reservation
failure, both jobs started on a missing check and on an exception.

These sessions simulate the bus. The separate GNOME runs use a real
private bus and synthetic jobs. The installed brain does not yet
supply a factory. It still relies on GTK alone (#926).

#### Transferring the publication identity

In the separate process trials, GTK connects to the stage before
Shell waits for the first writer. The hub generates a fresh random
acknowledgement for each publication, as the brain does. The test
sequence number controls timing only.

1. At publication the launcher creates one
   [`NoticeRequest`](shell/notice_receipt.py). Its `reserve_for_job`
   method checks the deadline, binding and nonblocking socket,
   then verifies the peer credentials.
2. The hub sends one `SCM_RIGHTS` writer with a zero byte followed by
   a compact JSON line containing the card ID, kind, acknowledgement
   and [deadline in microseconds](#the-deadline-on-the-writer-socket).
   A short write closes the connection so a partial line cannot mix
   with the next request. Shell consumes the first byte with
   `receive_fd` and reads the line before another transfer.
3. In the synthetic hub the card ID equals its kind. Shell compares both
   and the acknowledgement reported after GTK paint with the identity
   from the hub. Only a match can produce a `job <ack>` record. The
   hub still requires the original writer to be live at job start.
   Cancellation closes the reader even if the job never runs.

Run the session and transport checks on Linux.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py \
  -k 'session_transfers or notice_request or cancelled_request'
```

Both real session paths passed their generated identities to a
simulated launcher. Only fresh replies started the fake camera or
provider. A withdrawn writer, a wrong reply and a disconnected
launcher blocked both jobs. In separate private GNOME controls,
changing one character in the painted acknowledgement made Shell
reject both notices before writing a job record.

**Offline only.** The fixture serialises transfers on one connection.

##### Closing the notice pipe

Call `reserve_for_job` inside the task that publishes the notice and
waits for the job. A separate task that only sends the card would
retire the reader too early. The child job closes the reader as
soon as the check returns or raises. If the check never runs, the
publisher's completion callback closes it, even on cancellation.
A timer also closes it if the owner stalls. The read still checks
the original deadline, even if the timer has yet to run.

The [process fixture](tests/notice_process.py) checks that each
reader is closed before the next publication. The driver never
closes the reader itself. For `late`, the timer can win before the
poll. A closed reader is final. Its descriptor number may already
belong to a different pipe.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k job_reservation
```

In separate controls, removing task cleanup failed both cancellation
and early return. Removing cleanup at the check failed both success
and exception cases. Removing the timer failed the stalled task case.
The installed brain still has no launcher connection (#926).

#### A supervised brain session in private GNOME

Use the [private Shell fixture](#minimising-results) with
`NOTICE_JOB=session` and `NOTICE_RETURN=camera`, then
`NOTICE_RETURN=tryon`. Also pass `NOTICE_SESSION_PYTHON` inside
the clean environment. Set it to the absolute path of a Python
interpreter with the brain, test dependencies and Gio bindings.
For example, prepare a separate environment from the repository
root with the system Python that already imports `gi.repository.Gio`.
Use your worktree's artifact directory for `$artifacts`.

```sh
uv venv --python /usr/bin/python3 --system-site-packages "$artifacts/py"
uv pip install --python "$artifacts/py/bin/python" -e '.[dev]'
```

Run offline. The supervisor starts the [session fixture](tests/notice_session.py)
in the brain process. Two successive WebSocket sessions send twenty text requests
through the real dispatcher, keeping the same stage socket. GTK
renders each disclosure and reports the generated card ID and
acknowledgement to Shell. The fixture skips intermediate working
cards and previous results. By default it pauses at the session label after
`shown` so Shell can interrupt the job before `take_shown`.

“Take my picture” uses dry-run and a fake camera. “Try it on” uses
Guide because dry-run rejects the request before disclosure. The
front photo and garment are synthetic. The fetch, parser and provider
are fakes. The real compositor runs in memory. The test rejects
desktop commands, error events and spoken replies.

Expect twenty `session` lines and `Notice delivery checks passed`.
The third result flag detects buffered data with a closed writer.
The last reports entry into the camera or try-on job. The late case
expires the fixture's one-second receipt while the brain's original
paint deadline still has time left.

```text
session camera overlap result 1 1 1 0
session camera fresh result 1 1 0 1
```

##### Supervised brain startup

The [session helper](../../../tests/notice_launch.py) runs the same
[`running_server`](../../../src/freefall/server/__init__.py) context as
`freefall serve`. In this fixture the operating system picks a loopback
port for `/v1/session`. The control and stage sockets share a private
temporary directory. Only startup's token read and control path are
replaced. The synthetic launch token stays in memory.

The supervising process passes its local `notice_check_factory` when
starting the brain. The stage reserves a check before sending the
notice and spends it only at job start. If the channel goes away,
keep the factory in place and return no check. Omitting the factory
at startup selects the ordinary GTK-only path.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k supervised_startup
```

Both camera and try-on require fresh evidence after a paint. A
missing reservation, launcher exception or withdrawn approval must
dismiss the notice without starting a job. In isolated controls,
dropping the factory at startup failed all eight cases. Allowing
a paint alone on reservation failure failed the four missing and
exception cases.

In 16 private GNOME 48.7 sessions, 96/96 fresh requests started
one fake job and 0/192 invalid or interrupted requests started one.
These runs covered camera and try-on on Cairo and GL at scales
1 and 2, with and without a pause after the paint reply.

The installed launcher still has no trusted Shell channel (#926).
This change adds no CLI flag or new protocol message.

##### Launch header and other clients

The publisher sends
`X-Cachivache-Launch` with this run's synthetic token in the
WebSocket handshake. The brain attaches the stage and registers
the client for Undo. Closing the session must remove it.

On the first publication, after Shell observes the writer and
before the paint reply, two other clients ask for the same job.
One omits the header and one sends an unrelated token. Each can
connect and must receive the matching `camera` or `tryon` error
and a stopped task. Only the original session can publish.
Its notice and paint waiter must survive both refusals, and its
job must start once within the original deadline. These checks
run in both the paused and direct fixtures. The other clients do
not add any GTK requests.

Run the same handshake checks in the offline stage socket tests.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k other_clients
```

In 20 paused and eight direct GNOME 48.7 sessions, the brain
refused all 56 other requests. Each original job started once.
In separate controls, omitting or changing the publisher's own
header failed the attachment check for both notice types.

The fixture supplies its own token in memory. The installed app
still relies on GTK alone. The desktop launch path is outside
this fixture (#926).

##### Publisher disconnect after paint

On request 19, GTK has reported the paint and the launcher's
positive reply is waiting in the pipe. Close the publishing
WebSocket while the session is paused at its job label. Drain task
updates during the close so that a full receive queue cannot stall
the handshake. The brain must detach the publisher, dismiss its
notice and close the reader without spending the reply.

Request 20 comes from a new session with the same launch header.
Keep the brain, stage connection and Results window open throughout.
Only the new request may start a job.

```text
session tryon publisher result 0 1 0 0
session tryon fresh result 1 1 0 1
```

The socket tests also send the first paint acknowledgement with the
new card ID, then wait for the stage to process it. The new notice
must still be waiting. Its own acknowledgement starts one fake job.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k 'interruption and disconnect'
```

In 20 private GNOME 48.7 runs with Cairo and GL at scales 1 and 2,
all 20 disconnects dismissed the notice and all 20 retries ran once.
Both camera and try-on tests failed as expected in separate controls
that kept the old notice or accepted a stale acknowledgement.
The installed brain still lacks the Shell channel (#926).

##### Stop after paint

Requests 17 and 18 test Stop and a fresh request on the same
session. On request 17 the launcher still matches and its
positive reply is readable. After the brain receives `shown`, hold
the session at the job label and send the client's Escape message
(`computer.input.nack` with scope `escape`). Check for `Paused`,
a stopped task, a closed reader and a dismissal for this card
before the next request. The final check must never run. Request
18 must start once.

```text
session camera stop result 0 1 0 0
session camera fresh result 1 1 0 1
```

The brain also dismisses an interrupted disclosure while waiting
for paint or for the child job to check it. The dismissal uses the
original paint waiter, so it cannot remove a replacement under the
same ID. Once the job has consumed the notice, its own cancellation
handling applies. Test both kinds without GNOME from the repo root.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k interruption
```

Across 20 paused GNOME 48.7 sessions with Cairo and GL at scales
1 and 2, all 20 Stops dismissed the notice before its deadline.
All 20 retries started once. With the session code from #971 the
camera and try-on controls both stopped the task but timed out
waiting for the dismissal.

##### Job start without a pause after shown

Repeat the same private GNOME runs with `NOTICE_JOB=session` and
`NOTICE_DIRECT=1` inside the clean environment. This skips the
last four requests because Stop and disconnect require a pause. Expect
sixteen results and `Session ran without a pause after shown`.

The brain leaves the real session label callback in place. It
checks the launcher PID after Shell observes the writer, before
giving Shell the trial details. GTK injects interruptions **before**
sending `shown`. After that message Shell only reads the outcome.
There is no `seen` or `resume` exchange. The brain checks the live
binding and pipe locally inside `take_shown`. The fixture samples
the pipe there too, unless the expiry timer already closed it.

- `late` holds the raw reply until the original receipt expires.
- `lost` and `overlap` leave a positive record and a closed writer.
- `vanish` rechecks the launcher PID after the connection drops.
  `retire` keeps the successful PID check and a readable, open
  pipe. Both wait for the bus to deliver the loss before GTK
  sends its reply. Only the local binding check can catch `retire`.
- In `delayed`, `covered` and `queued` the pipe is empty and closed.

On private GNOME 48.7, run twice at scale 1 and three times at
scale 2 per renderer (Cairo and GL) and kind. Across 20 direct
sessions, all 100 fresh jobs started once. No invalid request
started a job (0/220), including 20/20 launcher retirements and
60/60 delayed, covered or queued notices. In separate controls
that ignored the local launcher binding, both `retire` jobs
started and the tests failed.

Keep the default run as well. It exercises a different order, with
interruptions after the brain has already accepted the paint.
Neither mode covers a loss the bus has yet to deliver, or a change
after the final local check. Only the fixture supplies the launcher.

##### Starting the watch from publication

In `NOTICE_JOB=session`, GTK starts the supervisor once. It sends
the trial number, deadline and fault directly to the brain on a
private FIFO (0600 in a temporary directory). Closing the FIFO
ends the sequence. Shell rejects the old per-request `watch` line.
In isolated controls that sent it instead of using the FIFO, both
camera and try-on failed before the first job.

1. The brain publishes a disclosure. The hub sends the one-use
   writer, notice identity and cutoff over the verified Unix connection.
2. Shell waits for readability on that socket without consuming
   the descriptor. It checks the Results window and starts the
   visibility watch before reading the writer and identity.
3. Shell validates the cutoff before sending `observed` on the test
   channel. Only then does the brain send the trial number and fault
   to Shell. This exchange provides no evidence of a paint.
4. GTK renders the disclosure directly from StageLink. It can
   report a paint before Shell consumes the writer. Only the
   original card, kind and acknowledgement can match. The job
   still needs its own live pipe and launcher binding.

In the earlier 14-request runs (#963), 20 private GNOME 48.7 sessions
produced 80/80 fresh starts and 0/200 invalid starts. Shell refused
all 40 hidden replies. One additional scale-2 Cairo try-on run
missed a timing assertion after the first fresh job under concurrent
load. It passed on rerun without changing the one-second deadline.

##### Overlap before the socket handler runs

A compositor paint can run while the descriptor is waiting in the
socket. [Shell checks for readability](shell/notice_commit.mjs)
before each paint, without reading the socket or scheduling frames.
An idle socket needs no window lookup. The first paint with data
waiting or the socket handler, whichever runs first, creates the
watch. The handler takes that same watch even if it already refused
the view or withdrew. A failed observation ends the trial.

Request 15 (`queued`) holds the consumer through a covered paint.
The helper disappears before Shell consumes the writer. GTK can
render during the overlap. It sends a raw paint reply despite the
refusal. Expect an empty, closed pipe before the original deadline
and one start on request 16.

```text
delivery camera queued 0
final camera queued 0
session camera queued result 1 1 0 0
session camera fresh result 1 1 0 1
```

On private GNOME 48.7, run twice at scale 1 and three times at
scale 2 per renderer (Cairo and GL) and kind. In 20 sessions,
all 20 queued overlaps stayed blocked. All 20 following requests
started. Across all 320 requests, 100/100 fresh and 0/220 invalid
requests started. With the pre-paint check disabled, both kinds
reported `armed` instead of `blocked` and the assertions failed.
Separate controls accepting that decision started both fake jobs.

This tests one outstanding notice at a time. Coverage starts with
the first observed readable socket. It cannot prove visibility
before that point or detect changes entirely between paints. The
installed desktop has neither this handshake nor a Shell guard (#926).

##### GTK paint before writer dispatch

Only in `NOTICE_JOB=session`, GTK no longer waits for an `armed`
or `blocked` signal. Shell checks the expected visibility locally.
The test controls which message Shell handles first, without sleeps
or a longer deadline. The hub always sends the writer before the card.

- Request 1 handles the writer first. Requests 2 through 14 race
  the two reads.
- From request 15 onwards Shell reads the GTK paint first. The
  descriptor socket must already be readable. Shell retains that
  one line while consuming the writer and then checks its sequence,
  card and acknowledgement against the original publication. The
  interrupted request stays blocked. The clear one runs once.

Expect `Paint before writer dispatch` to include 15 and 16 and
exclude 1. The default run still pauses at the session label after
`shown` to test interruptions before job start.

On private GNOME 48.7 all 20 sessions at the scales and renderers
above reported 15 and 16. All 100 fresh jobs ran once. None of the
220 invalid requests started a job. In separate controls, replacing
the last paint with an unsolicited line before publication, the
previous sequence number or a wrong acknowledgement stopped the
trial before the last job for both camera and try-on.

##### Launcher socket loss with a live writer

The [launcher factory](shell/notice_receipt.py) reserves one job pipe
per publication. Give it a nonblocking Unix socket, the verified Shell
PID and local checks for the current request and the original
binding. Create a new factory when that binding changes. Each
pending job keeps its original watch and deadline.

Passing a writer to Shell gives it a descriptor that can outlive
the control socket. Even with a positive reply buffered and the
writer still open, losing the connection must block the job.
The factory polls the socket without waiting at reservation and
on both sides of the reply check. A hangup, including the peer
closing its sending half, invalidates that reply.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k 'launcher_requires_control or factory_pins'
```

The camera and try-on tests close either endpoint, close the peer's
sending half, or disconnect during the final check. All eight losses
blocked the job. Skipping the control socket poll allowed all eight.
Both intact connections started one fake job each. In a separate
offline replay with a live writer, accepted replies after disconnect
fell from 100/100 to 0/100. This checks the private launcher only.
The installed app still relies on GTK (#926).

##### Deadline for each notice

Before publishing a camera or try-on disclosure, the brain takes
the earlier of the task expiry and the paint timeout, both on the
local monotonic clock. Routing and stage cleanup count toward
the task limit. Publishing counts toward both limits.
The launcher uses this cutoff to close the reader and to
reject late replies. The hub checks the cutoff again after the
last callback, even when the callback returns true.

A missing, nonfinite or expired deadline prevents reservation on
a supervised hub. The deadline stays out of the card and the
paint reply. The private desktop test can still
impose a shorter one-second limit for its late-reply case.
The ordinary GTK path keeps its existing timeout.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py -k 'supervised or factory_pins'
```

An offline pipe replay used a one-second budget, a simulated
two-second delay and a live writer. With a separate 30-second
launcher limit, the pipe accepted 100/100 late replies. With the
brain's deadline it accepted 0/100. Both accepted 100/100 fresh
replies. This isolates the pipe decision. The session already
checked its own deadline. No installed visibility check ran here.

##### The deadline on the writer socket

The private launcher sends `[card, kind, ack, deadlineUs]` with the
writer. Linux Python and GLib use the same monotonic clock. Python
rounds the absolute time down to whole microseconds and refuses a
value outside JavaScript's safe integer range.

Shell checks the publication on receipt. For a supervised session
it checks the same cutoff after the trial details arrive. The final
one-use decision requires a matching paint and time strictly before
that cutoff. A late test message cannot extend it. The same cutoff
also [bounds the trial exchange](#stalled-trial-channel).

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py
node clients/linux/desktop/tests/notice_commit.mjs
```

A separate display-free GJS replay used the fixture's `startHub`
with synthetic Python publishers, real Unix descriptor transfers
and a simulated clock at the final check. It covered camera and
try-on through both the publication and explicit request paths.
All 200 fresh replies started one fake job each. None of 200
replies at the cutoff did. The old three-field trial message
was rejected. Installed overlap protection remains open (#926).

##### Stalled trial channel

In the private session fixture, Shell sends `observed` and waits
for the trial number and fault. [Both operations](tests/notice_exchange.mjs)
are asynchronous and share one cancellation timer set to the absolute
deadline on the writer. Sending the acknowledgement consumes part
of the remaining time. The reply gets no extra time.

If the peer stops reading or leaves a reply unfinished, cancellation
ends the trial. The fixture stops the watch and closes the writer
and channel in its existing cleanup path. A fresh launch gets a new
connection. This timer covers only the exchange after receipt of
the writer. It ends before Shell waits for the GTK paint.

Run the Linux socket test with GJS and no display. The outer timeout
also catches a regression to a blocking write.

```sh
timeout 10 gjs -m clients/linux/desktop/tests/notice_timeout.mjs
```

The test fills the outgoing socket, withholds a reply or writes
only part of it. It also rejects a stale sequence and an extra field.
In a separate replay of the fixture's hub and cleanup code with
real pipes and a simulated watch, four stalled writers were still
open at 450 ms with a 120 ms deadline before the fix. After the fix
all 16 stalls closed the writer and stopped the watch once. All
eight fresh requests succeeded. These checks used synthetic camera
and try-on notices. Installed visibility still relies on GTK (#926).

##### Recovering from launcher disconnection

Shell keeps its original bus owner and both Unix sockets. Only its
auxiliary D-Bus connection changes. The [hub](tests/notice_process.py)
watches that connection's unique name as well as `org.gnome.Shell`.
A replacement must belong to the same verified Shell process. Each
job keeps the watch it started with. Its reader closes before the
hub accepts another binding.
Neither the GTK connection nor the WebSocket session restarts.

Requests 8 through 11 test two losses on the same session.

```text
session camera vanish result 1 0 0 0
session camera replay result 1 1 0 0
session camera retire result 1 1 0 0
session camera fresh result 1 1 0 1
```

- `vanish` closes the launcher before the hub checks its PID.
- `replay` sends the previous acknowledgement on the new job's pipe.
- `retire` closes the replacement **after** its PID check. The writer
  stays open with a positive reply queued. A bus round trip ensures
  the filter saw the loss before the local job check.
- `fresh` uses another new connection and the current paint reply.

Without the local launcher check, both `retire` jobs started and
the test failed (#959). In earlier controls (#957), omitting the
final pipe poll let both covered jobs start.

##### Notices painted under a pinned window

Requests 12 through 14 keep Results active. An opaque always-on-top
window hides the WebView and leaves the title bar exposed. Shell
checks stacking, bounds and focus through the covered frames.

- `delayed` holds the WebKit reply until the helper covers Results.
  The first covered paint withdraws the guard and closes the writer.
- `covered` moves the helper over Results before the request.
  Shell cannot arm a guard, so it closes the writer on arrival.
- `fresh` publishes a new notice in the clear.

Expect GTK to report a paint even under cover. Shell must reject
both hidden replies. The fixture uncovers Results before trying to
commit twice, then deliberately sends the raw `shown` message to
the hub despite the refusal. The job pipe must have no data and no
writer. The original deadline must still be in the future.

```text
delivery camera covered 0
final camera covered 0
session camera covered result 1 1 0 0
session camera fresh result 1 1 0 1
```

On private GNOME 48.7, run twice at scale 1 and three times at
scale 2 per renderer (Cairo and GL) and kind. In 20 earlier
14-request sessions (#961), Shell
refused 20/20 delayed and 20/20 initially covered replies. None
started a job after uncovering. All 20 following fresh requests ran.
Across the full sequence, 80/80 fresh and 0/200 invalid requests
started. In isolated controls that accepted the raw GTK reply
without checking the pipe, both hidden cases started both kinds
of job and the tests failed as expected.

**Offline only.** The fixture keeps Results selected and supplies
the launcher channel and test timing. The installed brain still uses
GTK alone.
This does not cover a Shell restart or a loss signal that arrives
after the local check (#926). No extension was installed or enabled.

#### Out-of-order notice replies

The private Shell fixtures above run the final pipe check inside
`StageHub.take_shown`. With `require_notice_check=True`, a paint
reply alone cannot start a camera or try-on job. The local launcher
binds one nonblocking check to the card ID and its exact paint waiter.
The stage socket cannot provide this check. The hub consumes it once,
after checking the original connection and before releasing the card
lock. Missing evidence, exceptions and expiry during the read all
stop the job.

Run the socket and session cases from the repository root.

```sh
.venv/bin/python -m pytest tests/test_notice_receipt.py tests/test_stage.py \
  -k 'out_of_order_jobs or required_notice_check or launcher_requires'
```

The socket test publishes camera and try-on notices together, gives
each a separate pipe and answers the second first. It starts the jobs
in both orders. Closing either writer after its reply blocked only
that job. Both real session paths also refused to start on a paint
reply alone with the check required. The camera and provider were
fakes.

On private GNOME 48.7, running each of `1`, `process`, `reuse` and
`loss` once per kind, renderer and scale allowed 56/56 fresh starts
and blocked 168/168 invalid ones. These Shell runs are sequential.
The installed launcher still lacks the trusted channel needed to
require this check. Visibility under pinned windows remains open
(#926).

#### Timing the notice redraw

Add `--redraw button` or `--redraw tray` to the Python invocation in
the [private Wayland command](#notice-visibility-on-wayland). The fixture waits
one second after mapping Status, then switches to Results for 20 pairs
of synthetic camera and provider notices without resizing. Expect
`40/40 confirmed` and no confirmation for the final hidden or clipped
notice. The tray case calls the action directly.

Each `redraw` line gives microseconds. From the switch, `reply_us`
ends when the host accepts WebKit's disclosure. `wait_us` covers
the remaining wait until confirmation and `total_us` covers both.
The fixture observes GTK's frame clock without requesting frames.
`first_us` ends at the first before-paint after the reply, measured
from that reply. `redraw_us` runs between the two before-paint signals.
`cpu_us` measures main-thread CPU from before-paint through after-paint
on the first frame. It excludes WebKit's separate process and Shell.

On headless GNOME 48.7 with Cairo, we tried replacing
`view.queue_draw()` in the first confirmation tick at 5c1e2b14 with
`view.get_root().get_surface().queue_render()`. Each cell gives
median / nearest-rank p95 in ms over 80 switches, two sessions in
opposite build order per control. All 320 switches confirmed.

| Control and redraw | Wait after reply | First frame CPU | Total |
| --- | --- | --- | --- |
| Button, WebView | 17.06 / 27.87 | 1.89 / 5.02 | 56.41 / 66.72 |
| Button, surface only | 13.65 / 21.84 | 0.19 / 2.30 | 49.14 / 72.89 |
| Tray, WebView | 23.03 / 29.25 | 1.90 / 3.22 | 57.52 / 73.91 |
| Tray, surface only | 14.25 / 22.67 | 0.21 / 2.43 | 52.03 / 59.01 |

**Keep the WebView redraw.** The surface experiment saved CPU but
raised button p95 and allowed a hidden camera notice to confirm with
GTK's default GL renderer. Repeat [Minimising Results](#minimising-results)
both with Cairo and with `GSK_RENDERER=cairo` removed. Check the
`renderer` line for the actual backend. Keep software rendering enabled.

Each version ran five times per renderer, twice at normal scale
and three times at double scale. On Cairo both blocked all ten hidden
notices. On GL, the WebView redraw also blocked all ten and allowed
all ten fresh replies after restore. The surface experiment confirmed
the hidden camera notice in all five runs and failed before try-on.

In separate Cairo traces both versions received a Wayland frame
callback between GTK ticks on 40/40 visible button switches.
In the minimised GL case the surface experiment committed without
requesting a frame callback and GTK ticked again 16 ms later. With
the WebView redraw, the callback arrived only after restore, when
the confirmation had expired.

### Status window check

The Linux CI job runs this check in both normal and high contrast on
Xvfb. The tray-only test runs first, before CI installs GTK 4.

Use an isolated display with GTK 4.12 or newer, libadwaita and PyGObject. From the
repository root on Linux with Xvfb and D-Bus installed, run

```sh
GDK_BACKEND=x11 GSETTINGS_BACKEND=memory GSK_RENDERER=cairo \
  xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/status_window.py
```

On a private Wayland display, use `GDK_BACKEND=wayland` and omit
`xvfb-run -a`. Add `ADW_DEBUG_HIGH_CONTRAST=1` to test high contrast.
The fixture opens its own status window with a fictional request and
records actions in memory. It never registers a tray item, launches the
assistant, captures a screen or opens the microphone.

In light and dark mode it cycles through all seven states, checks the
shortcut hint and resolves the logo and six status icons through GTK.
It checks that the headline, icon and action fit inside the window, and
verifies the primary action and close behaviour.

The fixture also asks GTK to paint all six symbolic icons with and
without the results dot in black and white at 16, 20 and 24 px. It
checks the colour of pixels with at least 75% opacity. These must
cover at least one eighth of each tile and differ in position across at least a tenth of the tile for every pair of states.
The dot must add at least 1/32 of the tile in the upper-right corner.
These thresholds catch faint or duplicated artwork. Only the icon texture
is read in memory. Check legibility in the installed GNOME panel separately.

### Recent request updates

The status window reuses up to six rows, newest first. It refreshes the
age, result and icon even when a request changes in place. Request text
and details appear as plain text. Clearing the history removes the rows.

While the window is open, one timer updates the labels at the next
minute change for any request. After an hour a request shows its local
time. Hiding the window, clearing the list or reaching an hour for every
request stops the timer. Reopening the window brings the times up to date.

The [status window check](#status-window-check) covers these transitions.
For timings alone, append `--measure` to that command. It measures the
synchronous `StatusWindow.render` call with six synthetic requests. GTK
settles between samples, outside the timer. These figures exclude layout,
painting and speech processing.

On cloud Xvfb with the Cairo renderer, each figure is median / p95 in
milliseconds for 30 updates after five warm-ups. The same fixture ran on
15076b1 and the branch.

| Update | Rebuild rows | Reuse rows |
| --- | ---: | ---: |
| Unchanged history | 2.99 / 5.69 | 0.21 / 1.68 |
| New request | 2.70 / 5.52 | 0.38 / 1.34 |
| Request completed | 2.71 / 4.93 | 0.22 / 0.30 |
