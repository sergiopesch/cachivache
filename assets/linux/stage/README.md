# Cachivache stage cards

Codex owns the first four card templates on `agent/codex/stage-cards` (#182).
Claude owns the stage window, schema and action bridge (#183). The examples
use synthetic data and the same renderer as the stage.

## Before and after

Each pair shows the same fictional request in two versions of Cachivache.
Open a sheet to compare the cards at full size.

| Cards | Light | Dark |
| --- | --- | --- |
| Weather, answer and search results | [Light](comparison/questions-light.jpg) | [Dark](comparison/questions-dark.jpg) |
| Now playing, volume and products | [Light](comparison/music-light.jpg) | [Dark](comparison/music-dark.jpg) |
| Working, notice and camera countdown | [Light](comparison/guidance-light.jpg) | [Dark](comparison/guidance-dark.jpg) |

**Before** uses the stage renderer at `277a038`, just before the glass
redesign. **Proposed** uses `85c8418` with the card changes from
#438 (`1cd64021`), #441 (`252151f7`), #445 (`686258dc`),
#460 (`2a86dd98`) and #463 (`f69e08ec`). All five changes were on `main`
by `67eaf18`. The sheets show individual cards. The spacing between
cards in the stage rail (#455) is separate.

For these captures, Chromium ran offline with reduced motion. Each
renderer received a copy of the same card data in a 510 px column.
The cover and jackets were drawn locally. The Burberry example has
no picture, so the card shows a shopping bag. The camera countdown
used sample data. Check notice text from a distance on the ThinkPad
as part of the installed window test.

## Wardrobe previews

Append `?wardrobe` to the preview URL for the [light](wardrobe-light.png)
and [dark](wardrobe-dark.png) examples. These show the profile, outfit,
colour choice, confirmation, try-on, avatar, comparison and listening layouts.
They use the stage renderer with fictional details. Buttons have no effect
outside the page. The try-on and avatar examples show preparation states.
They use no photos, measurements from a person or 3D models.

## Host

Load `cards.css` and `cards.js` as local resources. Call
`renderCard(container, card)` with a validated v1 card. Use one container per
card and reuse it for updates. The host sets `color-scheme`, `--accent-bg-color`
and `--accent-fg-color`. It owns the stage layout, schema validation, screenshot
masking and transport. The renderer marks private articles with
`data-private="true"`. The marker alone does not hide them.

Listen for a bubbling `card_action` event. Check its `detail` against the
current card and allowed actions before forwarding it to the brain’s
stage hub. The hub handles Dismiss and card-owned Undo, and routes other
actions to the publishing session.
The renderer never opens URLs or requests remote images.

### Keyboard focus during updates

You can switch to another window while an answer grows, shops return
more rows or an album cover loads. The first result asks GTK to bring
the stage forward. Later updates to that same result still paint without
another request for keyboard focus. The first priced or unpriced row
counts as a result even if the list is still pending.

The first camera card also comes forward. During a dry run, pose hints
and countdown ticks can then update while you work in another window.
An armed shutter, Stop and completion still ask for focus.

A new card, an error, a provider notice or a card with actions still
requests presentation. So does a result returning after a capture mask
or dismissal. A window manager decides which requests to honour.

With a second GTK window active on Xvfb under xfwm4, the second window
kept focus through 192 of 192 updates, up from zero on 4e77d1c1.
It also kept focus during all 120 dry-run pose updates, up from zero
on 52a9890b. Both checks covered both widths and themes. GNOME Wayland
focus behaviour still needs an installed check.

### Working state

A pending `status` card with `data.variant` set to `working` uses a short
local caption and icon. The stage recognises `searching`, `shopping` and
`weather`. All other labels show “Working…”. The public caption never
includes a title, query or transcript. The result reuses the same card ID,
even when the kind changes. Dismissing a cancelled request leaves earlier
cards in place.

If Stop dismisses a card before WebKit asks GTK to open the window,
the desktop ignores the late request. The bundled page includes the
card ID, state and update number in its local `shown` message. Install
the page and host together. The window check watches every change in
GTK visibility, since a brief opening would escape a final check.

If the card is already visible and the brain dismisses its last card,
GTK hides the window before sending the dismissal to WebKit. This keeps
a busy page from delaying Stop. When another card remains, the window
stays open. When a result replaces a notice or a full rail drops
its oldest card, the page reports which update left, even after paint.
A late report for an older update cannot remove a replacement with the
same ID. The page still reports an empty stage if Stop beats that report.

### Delayed button clicks

WebKit sends the card’s local `paint_seq` with each click. The desktop
forwards Undo and other actions only for the latest update of that card.
A new card in front leaves Undo available on an earlier result.
Dismiss can span updates to the same live card, so you can still stop
a fast stream. Removing the card, masking the stage or losing the
connection ends that interval, even if the same ID reappears.

In 20 offline trials per case, the desktop forwarded late Undo messages
after removal, eviction, replay or refresh 20 times each on 760e7044
and zero times each with this check. Dismiss during refresh still
worked 20/20 times. This covers clicks queued between WebKit and the
desktop. The hub still checks actions independently.

### Dismissing one card

Dismiss removes that card locally and sends the action to the brain.
If there are earlier cards, you can use them straight away. Dismissing
the last card hides the window. While the brain processes Dismiss,
a second click or a result for the same card cannot bring it back.
Undo still waits for the brain to report the change.

An offline WebKitGTK check held back the hub reply for at least 80 ms
and sent a result for the dismissed request. Before the reply, the
unwanted card remained in 240/240 trials on d0af426b and 0/240 after
the fix. Click to removal from the page took 85/90 ms before and
2/9 ms after (median/p95). This measures the page with a simulated
delay. The installed window still needs a display timing check.

### Closing the stage window

Closing the whole window (for example with Alt+F4) dismisses all live
cards, including earlier cards in the rail. Use a card’s Dismiss button
to close just that card. The window hides immediately, clears the page
and sends the regular Dismiss actions to the brain. That lets the
publisher stop work, such as a pending search. Closing the window
doesn’t undo an action that already ran.

A picture, a result or a paint report on its way for one of those
cards can’t open the window again while the brain confirms dismissal.
A fresh request can open it immediately. If the link drops, the brain
decides which cards are still live when the desktop reconnects.

In 240 offline GTK trials at both widths and in both themes, a late
update reopened the window 240 times on 70b0ea8c and zero times with
this change. The native close call took 0.30/0.76 ms before and
0.37/1.55 ms after (median/p95, with a local action recorder).
This measures the call, excluding the round trip to the brain and
time for the compositor to remove the window.

### Working card updates

When the result replaces a working caption, the first line, badge and
Dismiss button stay in place. Compare [Searching…](pending-search-light.png)
with [the answer](result-search-light.png) or [a refusal](refusal-search-light.png)
in the narrow WebKit window. The captures use fictional data. The offline
check measures all three positions and checks keyboard focus across the
14 card kinds, with up to two earlier cards. It uses plain text for cards
that still have preview content.

The offline window check streams products into the working slot, checks
keyboard focus and cancels a second request. The desktop logs arrival to paint for
each card. For the current 50 ms target (#506), look for `stage: working card acceptance
to paint` in the desktop's standard error. It includes delivery and time
waiting for GTK, which adding `accepted_ms` to the paint time would miss.

This second duration needs a live working card with `data.accepted_mono_us`
in microseconds from the same Linux monotonic clock. The desktop removes
the timestamp before sending the card to WebKit. Older cards still show
the arrival measurement. If a speech notice hides the rail before the
first frame, the clock keeps running until the card can appear. The stage
waits for the notice to go without polling for frames. A card replaced
or dismissed before its paint callback contributes no sample, so count
these separately in a live run.

For #506 the same local paint line now includes two WebKit timings.

- `first_callback` measures from the page receiving the update to the
  first animation callback that can show it. This includes rendering the
  card and any wait behind a notice.
- `frame_gap` measures the interval between that frame’s timestamp
  and the following one. A busy window may skip frames.

Both durations are in milliseconds. They help distinguish a slow update
from a long wait for the next frame. Neither tells us when the compositor
displayed the pixels. Keep the original arrival and acceptance measurements
separate. Older pages omit the pair, as does a wait over a minute.

### Working card timings

#### First request after launch

On the installed build [1e21128](https://github.com/sergiopesch/cachivache/issues/506#issuecomment-7852943076),
Working took 71.5 ms on the first request, then 9.1 and 17.7 ms. The
warm check below drops the first four samples. To keep the first
presentation, run one fictional request per fresh process. Use Bash
from the repository root, with the desktop dependencies installed.

```bash
set -o pipefail
for width in wide narrow; do
  args=()
  if [ "$width" = narrow ]; then args+=(--narrow); fi
  echo "$width"
  for launch in {1..20}; do
    PYTHONPATH=clients/linux/desktop xvfb-run -a dbus-run-session -- \
      /usr/bin/python3 assets/linux/stage/check_window.py \
      --working-timings first "${args[@]}" || exit 1
  done | python3 assets/linux/stage/paint_report.py || exit 1
done
```

Expect 20 Working samples per width and zero invalid records. Each
launch keeps the default theme. The stage loads its page while hidden
and receives Working as its first card. The clock starts at the host
just before sending that card and ends at the page's acknowledgement.
This excludes app startup, the brain and transport. Disk caches can
persist between launches.

In a cloud WebKitGTK trial with software rendering, preparing the
hidden GTK surface early (`window.realize()` after loading was requested)
gave mixed results. We alternated order within 20 pairs per width
after a setup pair. Times are median / p95 in milliseconds. Total time
runs from stage construction to acknowledgement in each launch.

| Width | Surface | Working | Total time |
| --- | --- | --- | --- |
| Wide | Default | 280.05 / 357.0 | 737.55 / 899.0 |
| Wide | Early | 249.30 / 286.9 | 667.45 / 742.2 |
| Narrow | Default | 260.05 / 322.3 | 696.30 / 773.8 |
| Narrow | Early | 254.00 / 311.5 | 687.80 / 780.3 |

None of the 80 samples met 50 ms. The median gap between the first two
frame callbacks alone was 232 ms wide and 217.5 ms narrow by default.
Early preparation raised narrow total p95, so the app still uses the
default. The installed Wayland timings remain the target for #506.

#### Warm requests

How long does “Checking the weather…” take to appear when a shopping
list is already open? Compare an empty window with 12 fictional jackets
in the rail ([light](working-with-shop-light.png), [dark](working-with-shop-dark.png)).
Run each case on an idle machine from the repository root.

```bash
set -o pipefail
for scenario in empty shop; do
  for width in wide narrow; do
    args=()
    if [ "$width" = narrow ]; then args+=(--narrow); fi
    echo "$scenario $width"
    PYTHONPATH=clients/linux/desktop xvfb-run -a dbus-run-session -- \
      /usr/bin/python3 assets/linux/stage/check_window.py \
      --working-timings "$scenario" "${args[@]}" |
      python3 assets/linux/stage/paint_report.py || exit 1
  done
done
```

Each run clears the stage before each sample and waits for the shop
acknowledgement first in the shop case. It discards four warm-ups per
theme, then reports 20 light and 20 dark updates. Expect 40 Working
pairs and zero invalid records per report. The synthetic acceptance
clock starts just before the host shows Working. It excludes the brain
and socket. Only an installed run with a real acceptance timestamp can
measure the full path for #506.

On cloud WebKitGTK with software rendering, we ran the original style
at `80388e21`, the trial style twice, then the original again. Each
row pools both widths and themes. Times are median / p95 in ms.

| Earlier result | Working shadow | Host to acknowledgement | Within 50 ms | Page to first callback | Within 16 ms |
| --- | --- | --- | --- | --- | --- |
| None | Original | 27.25 / 41.9 | 157/160 | 12 / 15 | 157/160 |
| None | Inset only | 27.60 / 48.0 | 153/160 | 12 / 18 | 150/160 |
| Jackets | Original | 38.50 / 50.5 | 151/160 | 12 / 16 | 153/160 |
| Jackets | Inset only | 38.65 / 76.4 | 122/160 | 12 / 20 | 136/160 |

Most of the extra misses came from the wide window with jackets.
In a separate comparison in the same order, removing only the shop
card’s inset shadow in the rail improved the 50 ms count from 147 to
153 of 160 but reduced the 16 ms count from 152 to 148. We kept both
shadows. The runs vary enough that neither change shows a reliable win
on both clocks. The callbacks cannot establish when pixels reached
the display.

### Summarising a stage run

For #506, pipe the desktop's standard error from one approved run into
`python3 assets/linux/stage/paint_report.py`. Use plain lines starting
with `stage:` (message only, without journal timestamps). Keep separate
runs for different builds or scenarios. Share just the summary, together
with the revision, scenario and whether this was the installed window.

To try the report without a desktop or log file, run this from the repository root.

```sh
python3 assets/linux/stage/paint_report.py <<'EOF'
stage: card demo pending painted in 22 ms first_callback=6.0 ms frame_gap=16.0 ms
stage: working card acceptance to paint 28.1 ms
stage: card demo ready painted in 31 ms first_callback=15.0 ms frame_gap=16.0 ms thumbnails=2 thumbnails_next=3 thumbnails_expected=3
EOF
```

- Each clock has its own sample count, median and nearest-rank p95.
  The 16 ms count uses the first page callback. The 50 ms count uses
  Working acceptance through acknowledgement. Both use the rounded log
  values. Neither proves when GNOME showed the pixels.
- Picture counts are per update. In the example the one eligible update
  is complete only at the second callback. Updates with zero or unknown
  expected pictures stay outside that denominator.
- For the 16 ms picture target, divide `complete_within_16ms` by
  `timed` on the **Picture deadlines** line. Count an update only if
  its first callback came within 16 ms and all expected pictures were
  ready at that callback. The example above has one timely callback
  (`within_16ms=1`) but no complete set by that deadline
  (`complete_within_16ms=0`). A complete set at a late callback also
  misses. Report `untimed` separately. With no timed picture updates,
  the result is unknown.
- A missing sample is never timed as zero. Check `invalid records` for
  malformed stage lines. The command exits with status 1 if there are
  no usable measurements. It reads only standard input and writes no
  files. It never prints IDs or other log text.

## Offline preview

From the repository root run `python3 -m http.server 8799 --bind 127.0.0.1`.
Visit `http://127.0.0.1:8799/assets/linux/stage/preview.html` in a local browser.
Stop the server after the check. The sample sheet shows the four real templates
together so that the two themes are easy to compare.

- Append `?camera` for four sample camera states. The countdown comes
  from the shutter. The card never starts a timer, opens the camera or
  receives a photograph. See the [light](camera-light.png) and
  [dark](camera-dark.png) previews.
- Append `?products` to compare a partial search with a completed one.
  The [light](products-light.png) and [dark](products-dark.png) examples
  use fictional prices, sizes and locally drawn jackets. The bag marks
  a missing picture. The stage ignores retailer links and remote images.
  Product names take up to two lines. Hover for the full name. Details
  after the first spaced middle dot sit on a separate muted line.
- Append `?test` to check actions, updates, keyboard focus, inert source text,
  private markers, pending and error states and viewport overflow.
- Append `?measure` for timings in milliseconds. Keep the tab visible with the entire first card in view.
  Each template fills the same pending slot, with five warm-ups and 30
  measured updates. The interval ends two animation frames after the call
  starts. This estimates a paint opportunity. Measure presentation on the
  ThinkPad separately with the integrated WebKitGTK stage.
- Capture the plain page at 1,110 CSS pixels wide, full height, once per
  colour scheme, with reduced motion enabled. The data is fictional.

## Studio view

The camera stays off until the first pose instructions are visible. The
stage confirms the first card with its one-use token after two WebKit
frames and the native window check. Dismiss or a missing confirmation
within 30 seconds (less if the task expires sooner) ends the wait without
opening the camera. The check only covers startup. The shutter stays
unarmed and the existing capture rules still apply.

Run the renderer check on a disposable display without a camera or network.

```sh
PYTHONPATH=clients/linux/desktop GSK_RENDERER=cairo xvfb-run -a dbus-run-session -- /usr/bin/python3 assets/linux/stage/check_camera_visible.py
```

In cloud WebKit, the masked card gave no reply. All 22 visible cards
received a matching reply, up from zero on c6b7396f. After two warmups,
time from delivery through the paint callback was 32.54 ms median and
37.94 ms p95, previously 33.44 and 43.81 ms. These timings exclude any
wait to open the window and do not measure the physical camera.

The countdown stays in place as the pose instructions change. The same
Dismiss button stays active through hints and ticks. A change in shutter
mode or the end of capture retires that button. The next one appears in
the same spot, even when the studio photos arrive.

On Xvfb, the WebKit check focused Dismiss before an update and activated
that original button afterwards. It sent exactly one dismissal in 120 of
120 trials, up from zero on d06bfaa9. The installed check is to press
Dismiss, hold through a countdown tick and release over the button.

The private studio card shows up to three checked poses on white.
Each picture keeps its proportions and the caption stays in place
while the JPEG loads. The card distinguishes
a dry run from a confirmed save. Empty or invalid sets show a retry notice.
If WebKit cannot open one photo, the notice replaces all the poses and
the save label. Dismiss keeps keyboard focus.

Only inline baseline JPEGs up to 720 px per side and 96 KiB each are
accepted. The WebKit check uses synthetic colour panels, including a
landscape panel, and measures the frames and captions before and after
loading. The local paint log uses the same three counts as the product
card below, with a limit of three. If the notice removes a loaded pose
between samples, the log gives only the first count. It contains no
picture data.

### Studio picture timings

In normal contrast, the camera and studio cards keep their tint and
border but skip the shadow during capture and preview. These narrow
WebKit examples use drawings and a dry run.

| Card | Light | Dark |
| --- | --- | --- |
| Camera | [Before](camera-narrow-before-light.png) · [After](camera-narrow-after-light.png) | [Before](camera-narrow-before-dark.png) · [After](camera-narrow-after-dark.png) |
| Studio | [Before](studio-narrow-before-light.png) · [After](studio-narrow-after-light.png) | [Before](studio-narrow-before-dark.png) · [After](studio-narrow-after-dark.png) |

Run the [window check](#live-stage-window) with `--studio-timings`,
then repeat with `--narrow`. Each theme gets four warm-ups and 20 fresh
sets of three synthetic JPEGs. Each set replaces a completed camera card.
WebKit measures `attachment` from page receipt until a mutation observer
sees all three expected pictures in order, even if the last one arrives
after both callbacks. The following `stage: card` line gives the time
from desktop receipt to acknowledgement and the picture counts for
[`paint_report.py`](#summarising-a-stage-run).

On cloud Xvfb we ran the same check on 4515fe02, twice without the
shadows, then again on 4515fe02. Each row covers 80 sets across both
themes. Times are median / p95 in milliseconds.

| Window | Shadows | Attachment | Within 16 ms | All at first callback | Acknowledgement |
| --- | --- | --- | --- | --- | --- |
| 960 × 600 | On | 14.5 / 28 | 53/80 | 67/80 | 56 / 71 |
| 960 × 600 | Off | 13 / 16 | 77/80 | 79/80 | 32 / 42 |
| 375 × 700 | On | 14 / 21 | 67/80 | 77/80 | 41 / 71 |
| 375 × 700 | Off | 13 / 20 | 70/80 | 79/80 | 31 / 46 |

Both builds had every set by the second callback. With shadows off,
13 sets still took longer than 16 ms to attach. Neither measurement
shows when the display presented the pixels.

## Try-on

The private sending card names the item and tells you which provider
will receive your photo. The result shows the item, price when available,
provider and percentage of the picture generated. Dismiss is the only
action. It stays in place when the preview or a retry notice replaces
the sending card, even if the window skipped the Working message.
The stage ignores the shop link.

The preview keeps the tinted surface and border. Dropping the shadow
reduces the work WebKit does as the picture appears. The provider
notice and high-contrast view keep their previous styling. These
375 × 700 captures use a synthetic drawing. No photo was sent.

| Before | After |
| --- | --- |
| ![Jacket preview with shadow](tryon-edge-before-light.png) | ![Preview with a plain edge](tryon-edge-after-light.png) |
| [Before in dark mode](tryon-edge-before-dark.png) | [After in dark mode](tryon-edge-after-dark.png) |

Before a try-on upload, the brain can ask whether the provider notice
appeared. The desktop keeps the one-use acknowledgement out of the page
and logs. It replies only for the latest private sending card, after the
whole notice has been in view across two animation callbacks in a mapped,
unminimised window. Closing, replacing or masking the card before paint
cancels the reply. This checks what the app displayed. It cannot tell
whether you read the notice or another app covered the window.

The result needs a private card, an explicit `unaltered: true` from the
brain and a single inline baseline JPEG up to 1024 px per side and
256 KiB. It keeps the picture in proportion. Invalid results show
“Try another item.” If the picture fails after the card appears, the
screen reader status changes to “Card failed to load” without naming
the item or provider. The stage cannot verify the original photo itself.

Run the window check below with `--tryon-timings`, then repeat with
`--narrow`. Each theme gets ten fresh synthetic JPEGs per case after
four warm-ups. The `direct` case replaces a preview. The `after_notice`
case waits for the provider notice to be acknowledged before each
preview. Neither case contacts a provider.

- `attachment` starts when the page receives the preview and ends when
  a mutation observer sees that JPEG in the card. Both timestamps use
  WebKit’s clock. A late picture can arrive after both callbacks.
- The following `stage: card` line still works with `paint_report.py`.
  Its elapsed time starts earlier, at desktop receipt, and ends when
  the desktop hears back after two animation callbacks.
- Each case reports median, nearest-rank p95 and the number attached
  within 16 ms. With ten samples the p95 is the slowest sample.
  These measurements exclude display presentation.

On cloud Xvfb, four passes per build gave 80 previews per width across
both themes. Times below run from arrival at the desktop to WebKit’s
acknowledgement. The first callback counts pictures already attached
to the card. All pictures were attached by the second callback.

| Window | Median / p95 on d0ceb9d8 | Median / p95 without shadow | Pictures at first callback |
| --- | --- | --- | --- |
| 960 × 600 | 59 / 101 ms | 38 / 90 ms | 75/80 on both |
| 375 × 700 | 48 / 85 ms | 29 / 84 ms | 78/80 → 71/80 |

When the provider notice came first, acknowledgement across both widths
fell from 55 / 117 ms to 34 / 72 ms. Fewer pictures were attached at the
first callback (150/160, down from 157/160). On both builds, 159/160
were attached within 16 ms of the preview entering the page. These
checks cannot establish when the display showed the picture.

A separate comparison using the page receipt clock replayed the
same fixture on d0ceb9d8 and 0dce74f7 in that order, then in reverse.
Each row pools both widths and themes, with 80 pictures per build.
Times are median / p95 on cloud Xvfb during the offline test suite.

| Path | Attachment before → after #661 | Within 16 ms | At first callback |
| --- | --- | --- | --- |
| Direct | 7 / 12 → 8 / 15 ms | 79 → 77 | 74 → 72 |
| After notice | 7 / 19 → 8 / 17 ms | 74 → 74 | 72 → 72 |

After the notice, four pictures on each build missed the first
callback despite attaching within 16 ms. A callback count alone
cannot tell us how long the picture took. All pictures were present
at the second callback. The installed window still needs checking.

## Product pictures

The stage reserves a space beside each item so the list stays still as
pictures arrive. It accepts up to 12 inline JPEGs in `items[].thumb`,
each at most 240 pixels on its longest side and 16 KiB. A missing or
invalid picture leaves the bag in place. The live stage check uses
local test images and checks the row positions, limits and replacement
of a previous picture.

Once the window receives a priced item, its picture can load while
the search continues. An unpriced item waits until the list is ready
because the catalogue may replace it. The list never waits for pictures.
Any that finish late arrive together in one update.

A repeat search can show cached pictures with the first results. The
shop fetches each missing picture once per list, even when several items
share it. Each row still counts towards the size limit. If a shop times
out, the refresh keeps pictures already in the cache.

If a price arrives while the same JPEG is loading in the same row,
the stage keeps the original image request. A changed picture gets a
new frame so the earlier image cannot replace it when it finishes.
A failed load leaves the bag visible and can be retried on an update.

If you select a name to copy, the highlight stays while other shops
answer, another row changes or the search finishes. In these fictional
375 × 700 examples, the shopper selected “Waxed cotton jacket” just
before the list grew from two to eight items.

| Before | After |
| --- | --- |
| ![The second name lost its highlight](shop-stream-before-light.png) | ![Waxed cotton jacket stays selected](shop-stream-after-light.png) |
| [Dark before](shop-stream-before-dark.png) | [Dark after](shop-stream-after-dark.png) |

In offline WebKit, selection survived 288 of 288 updates across both
widths and themes, up from zero on ac0ebe73. Median and p95 time to
acknowledge an update went from 42/69 to 38/54 ms wide and 30.5/43
to 30/44 ms narrow. For additions alone, narrow p95 rose from 37 to
56 ms. The installed window still needs a timing check.

The highlight also stays when the selected item gets a price, sizes
or a sold-out label. The brand, full name and listing URL must still
match in the same row. A different URL clears the selection even if
the names match. In offline WebKit at both widths and in both themes,
a backwards selection of “cotton” survived 192 of 192 updates to the
same jacket, up from zero on 37aaa05d.

When only the pictures change on a ready list, the stage updates their
frames in place. You can select a product name and still copy it after
the images load. A new price or a change in stock still updates the text.

In both captures the first name was selected before four pictures
arrived. WebKitGTK includes the selection highlight in these 375 × 700
snapshots. The shop and products are fictional.

| Before | After |
| --- | --- |
| ![The selection disappeared](shop-selection-before-light.png) | ![Waxed cotton jacket remains selected](shop-selection-after-light.png) |
| [Before in dark mode](shop-selection-before-dark.png) | [After in dark mode](shop-selection-after-dark.png) |

The first change (#610) removed the inset shadows from the list and
rows at standard contrast. These 375 × 700 WebKitGTK captures show
the same fictional jackets with Dismiss focused.

| Before | After |
| --- | --- |
| ![Jackets with inset shadows](shop-edge-before-light.png) | ![Jackets with plain borders](shop-edge-after-light.png) |
| [Before in dark mode](shop-edge-before-dark.png) | [After in dark mode](shop-edge-after-dark.png) |

On cloud Xvfb, each update added 12 fresh JPEGs to an already priced
list. Median time from GTK arrival to paint acknowledgement fell from
180.5 to 129.5 ms wide and 180 to 156.5 ms narrow. The p95 fell from
234 to 174 ms wide but rose from 226 to 263 ms narrow. The comparison
includes both themes and all 80 wide and 160 narrow updates per build.
The narrow p95 needs checking on the installed window (#506).

At standard contrast, tints now separate products and sizes. The list
keeps its outer edge. High contrast retains the individual outlines.
Switching contrast keeps the sizes in place. These 375 × 700 snapshots
show the selected name after 12 fictional pictures arrived.

| Before | After |
| --- | --- |
| ![Outlined products and sizes](shop-surface-before-light.png) | ![Tinted products and sizes](shop-surface-after-light.png) |
| [Before in dark mode](shop-surface-before-dark.png) | [After in dark mode](shop-surface-after-dark.png) |

On cloud Xvfb, 40 late batches per width and build gave these times
from GTK arrival to WebKit acknowledgement. The last column counts
updates with all 12 JPEGs attached by the first callback.

| Width | Median, ms | p95, ms | All 12 at first callback |
| --- | ---: | ---: | ---: |
| Wide | 93 → 76 | 118 → 127 | 34 → 34 |
| Narrow | 118.5 → 71 | 180 → 102 | 39 → 24 |

All 12 were attached by the next callback in every run. The first
callback itself arrived sooner at the narrow median (48.5 → 42 ms).
In a repeat timing the last image attachment, narrow acknowledgement
again improved at the median (139.5 → 109.5 ms) but p95 rose from
184 to 218 ms. All 12 were present at the first callback in 25/40
updates, down from 35/40. Check first-frame completeness and p95
at both widths on the installed app (#506).

A product card records three counts in the local paint log. For example,
`thumbnails=7 thumbnails_next=10 thumbnails_expected=12` means seven
pictures were attached at the first eligible animation frame and ten
by the acknowledgement on the next frame. Twelve rows passed the inline
JPEG checks. Two pictures were still missing and may have failed to decode.

The figures include rows below the fold. A bag icon adds nothing to the
loaded counts. An expected count of zero means there were no eligible
pictures to load. The stage never waits for pictures or logs their contents.
The desktop ignores a count for any other kind of card, even if it
replaces a list with the same ID. Its paint timer stays active until
the correct acknowledgement arrives.
Use the count to check loading without a screenshot. It cannot confirm
which pixels were visible on the monitor.

### Shop picture timings

Run from the checkout root with the [window check dependencies](#live-stage-window).
This opens a separate test window on Xvfb. It uses fictional jackets
and local JPEGs, with no connection to the running app or a shop.

```sh
for width in '' '--narrow'; do
  GDK_BACKEND=x11 GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1 \
    PYTHONPATH=clients/linux/desktop xvfb-run -a dbus-run-session -- \
    /usr/bin/python3 assets/linux/stage/check_window.py --shop-timings $width
done
```

In `together`, the first result replaces Working with prices and
12 pictures. In `late`, the prices arrive first. The check selects
the first name and focuses Dismiss, then verifies both after the
pictures arrive. Each batch uses fresh 240 × 180 JPEGs generated
before the timed update.

Each line gives the WebKit viewport, theme and case. After two warm-ups,
the check reports 20 updates. Median and nearest-rank p95 run from
GTK receipt of the update with pictures to the paint acknowledgement.
Within the page, `first_callback_median` measures from receipt in
JavaScript to the first eligible callback. `frame_gap_median` uses
the timestamps of the two consecutive animation frames. These clocks
start at different points, so the medians need not add up.
`complete_first` and `complete_next` count **updates with all 12 pictures**
at each callback, including rows below the fold. After timing, the check
waits for any remaining pictures and fails if they never load.

For #506, record the stage revision and keep widths and themes separate.
The stage assets come from the desktop package on `PYTHONPATH`. An
approved Wayland check against the installed package uses its app
directory and the session display instead of the checkout and Xvfb.
Follow the ThinkPad rules in [AGENTS.md](../../../AGENTS.md) first.
A successful run measures callbacks and cannot establish when the
monitor displayed the pictures.

## Now playing

Append `?music` to see the [light](music-light.png) and [dark](music-dark.png)
examples. Both tracks are fictional. The first has a locally drawn test
cover. The second shows the record used when artwork is missing or invalid.
Only the optional `artwork` field can supply a cover, as an inline JPEG
up to 320 × 320 pixels and 96 KiB. The stage ignores remote URLs.

The [live stage check](#live-stage-window) starts with a fictional playlist,
then supplies a solo track or a duet, followed by a locally generated JPEG.
The [duet in the narrow window](duet-dark.png) has room for two lines each
of title, artists and album. Longer text wraps and the card can grow.
In both examples the card, cover, playback row and Dismiss button stay
still at both widths in light and dark. Dismiss keeps keyboard focus.

When only the cover changes, the stage keeps the artist names selected
and Dismiss focused. Replaying the same cover reuses the image. Removing
it brings back the record. The offline WebKit check kept the selection in
80/80 updates across both widths and themes, up from 0/80 on cc7a4c0c.

Before the fix | After the fix
--- | ---
![Highlight lost](cover-selection-before-light.png) | ![Artist names still selected](cover-selection-after-light.png)
[Dark before](cover-selection-before-dark.png) | [Dark after](cover-selection-after-dark.png)

## Card surfaces

GNOME high contrast, a browser contrast preference or reduced transparency
keeps the card opaque. WebKitGTK 2.52 recognises the contrast query but
neither transparency value. It uses the tint at normal contrast. The
coloured backdrop belongs to the preview only. The stage adds no extra
windows and uses no backdrop blur. To check the fallback, emulate reduced
transparency, reload with `?test` and check that the card stays solid.
The checks also exercise a private status message.

[Light preview](light.png) · [Dark preview](dark.png)

## Live stage window

The desktop app now embeds the stage in its [Results view](../../../clients/linux/desktop/README.md#viewing-results).
The standalone window below is still used for renderer checks. On isolated
Xvfb, 20 unmarked Working-to-answer trials mapped that window 20 times in standalone
mode and zero times through the desktop callback. This measures GTK maps,
not installed Wayland placement. Hidden cards can wait for an explicit
reveal, so their paint times include that wait.

For a spoken request the first replacement can carry an integer
`data.reveal_mono_us` equal to the latest live Working mark
(`data.accepted_mono_us`) for that card ID. The host removes both marks
before sending data to WebKit. Only the current reply within 30 seconds
of acceptance can show Results. If WebKit has yet to reply, consecutive
updates to the same answer or shopping list share the initial deadline.
They cannot reopen Results after the first reply. A mask, reconnect or
dismissal cancels the request. Provider and camera acknowledgements still
require a visible paint. Run `check_quiet.py` on an isolated display and
private session bus to exercise passive and spoken results, Stop, replay
and disclosure.

The [light](window-light.png) and [dark](window-dark.png) captures show
the GTK window with fictional music, volume and weather data. Cards that
replace a working caption or a loading placeholder start at the top.
Most other cards sit in the centre when shown alone. Earlier cards keep
their full contrast and move below the current one when the window is
760 pixels wide or narrower.

If a Studio or try-on photo fails to load after a newer result appears,
the earlier card shows its message in the side column. In this 960 × 600
WebKitGTK window, the message used to shrink the answer from 600 to 280 px
and move Dismiss 320 px to the left. The answer now keeps its width and
the focused button stays in place.

| Before | After |
| --- | --- |
| ![The wool care answer wraps in a narrow column](rail-photo-before-light.png) | ![The answer keeps its width beside the try-on message](rail-photo-after-light.png) |
| [Before in dark mode](rail-photo-before-dark.png) | [After in dark mode](rail-photo-after-dark.png) |

In this 375 × 700 WebKitGTK window, the focused Dismiss button used to
move up 128 px as the six-hour forecast arrived. It now stays in place.
The offline check also tracks the first title line, badge and start of the
content when the title and card variant stay the same. A loading music
card reserves two title lines whether a song, “Nothing playing” or an
error arrives.

| Fictional weather | Before | After |
| --- | --- | --- |
| Loading | ![Centred placeholder](weather-before-loading.png) | ![Placeholder at the top](weather-after-loading.png) |
| Forecast | ![Dismiss moved up](weather-before-forecast.png) | ![Dismiss stayed in place](weather-after-forecast.png) |

In a wide window, earlier cards stay in view as you scroll through a
shopping list or long answer. The column scrolls separately if it fills
up. Both captures show the same fictional results in the 960 × 600 GTK
window.

| Before | After |
| --- | --- |
| ![Earlier results sit below the visible part of the jacket list](rail-before.png) | ![Music and care advice stay beside the jackets](rail-after.png) |

Answers start at the top so the first line and Dismiss button stay still
while more text and sources arrive. This also applies when the first update
already contains text. If you scroll down a long answer, the next update
keeps your reading position.
See the [light](answer-light.png) and [dark](answer-dark.png) WebKit captures
at 375 × 700 with a fictional wool care question and source.

You can select part of an answer to copy while the rest arrives. The
stage appends new words to the paragraph and updates the sources
separately. If a retry changes the earlier words, the new answer replaces
the old one. These 375 × 700 captures show the selection after the last
sentence arrived.

Before | After
--- | ---
![Selection lost on update](answer-selection-before-light.png) | ![The selected phrase stays highlighted](answer-selection-after-light.png)
[Dark before](answer-selection-before-dark.png) | [Dark after](answer-selection-after-dark.png)

On narrow screens the cards scroll together. If you scroll past a
volume change to read an earlier answer, the next request opens at the
top. Dismiss it to return to your place. Both gaps shrink to 10 px
while three cards are on screen and return to 16 px between two cards.

In cloud WebKitGTK at 375 × 700, the new card was fully visible in
64 of 64 trials, up from zero. All 16 simulated provider notices
received confirmation. The check used fictional data in both themes.

| Before | After |
| --- | --- |
| ![The new song is above the viewport](next-result-before-light.png) | ![The song appears above the volume change and wool care answer](next-result-after-light.png) |
| [Before in dark mode](next-result-before-dark.png) | [After in dark mode](next-result-after-dark.png) |

If you scroll back to the answer while Working is on screen, the
result also opens at the top when it replaces Working. In 48 narrow
WebKitGTK trials with music, volume and try-on cards, all 48 results
were fully visible, up from zero. Dismiss restored the earlier scroll
position in both builds. All 16 simulated try-on notices received
confirmation after the fix. The clipped notices received none before
it. These examples use fictional data and send no photos.

| Before | After |
| --- | --- |
| ![Only the bottom of the try-on notice is visible](working-scroll-before-light.png) | ![The full try-on notice and Dismiss button are visible](working-scroll-after-light.png) |
| [Before in dark mode](working-scroll-before-dark.png) | [After in dark mode](working-scroll-after-dark.png) |

As an answer grows, WebKit used to redraw a blurred shadow around the
whole card. Answers now use a thin inset edge. These
375 × 700 WebKitGTK captures show the same answer with Dismiss focused.

| Before | After |
| --- | --- |
| ![Wool care answer with an outer shadow](answer-shadow-before-light.png) | ![Wool care answer with an inset edge](answer-shadow-after-light.png) |
| [Before in dark mode](answer-shadow-before-dark.png) | [After in dark mode](answer-shadow-after-dark.png) |

Across 128 updates per width and build on cloud Xvfb, the median time
from stage arrival to paint acknowledgement fell from 38 to 29 ms in
the wide window and from 34 to 29 ms in the narrow window. The 95th
percentile fell from 82 to 39 ms wide and from 87 to 35 ms narrow.
These timings include the wait for the next WebKit frame. The installed
window still needs a separate check.

The speech card gives one short next step. For example, if a follow-up
has no clear context, it says “Ask the full question.” If no window takes
the card, the notification keeps the full explanation. In hands-free mode
the app still ignores speech that contains no clear request.

These 375 × 700 captures show the same fictional speech input before
and after the change. The session sent each notice to a test stage.

| Before | After |
| --- | --- |
| ![Three lines explaining the refusal](speech-before.png) | ![One line asking for one request](speech-after.png) |

If a web or shop search has no key, the notice points to Cachivache keys.
Web searches show the same prompt for HTTP 401, 403 or [an invalid
Brave token](https://api-dashboard.search.brave.com/documentation/guides/authentication)
(422 with `error.code` set to `SUBSCRIPTION_TOKEN_INVALID`). For a
temporary web failure or an interrupted shop search, the notice asks
you to try again later. Without a stage window, the notification keeps
the full explanation.

The same missing key in a 375 × 700 window looks like this.

| Before | After |
| --- | --- |
| ![Three lines including the environment variable](search-before.png) | ![Check your Brave Search key](search-after.png) |

A standalone speech notice sits in the centre. A refusal that replaces
Working stays where the caption was, even as earlier cards disappear.
Dismiss the notice or wait for it to clear and the previous card returns. When the notice
expires, the previous control regains focus if it still exists.
This also works when a refusal replaces the working card in place
while a button on an earlier card has focus. A Studio or try-on
photo can fail to load after its card appears. The stage remembers
which control had focus when the error hid the earlier cards.
If that control disappears too, focus returns to the remaining card.
Manual dismissal moves focus to the card. A newer result replaces the notice
immediately and restores the original control if it survives. If a
refresh replaces the control, focus goes to the article so holding
Enter cannot activate the new button. Closing that result returns to
the previous card or hides the window if no other cards remain.
The old notice cannot reappear when you close the result, even if
its timer is still running.

The newest card has an accent outline. With three results, the forecast
uses a single row of hours and the narrow window reduces the gaps between
cards. The same 375 × 700 GTK stage shows the difference below. All data
is fictional.

| Before | After |
| --- | --- |
| ![The music card runs below the window](three-before.png) | ![All three cards fit and the forecast is outlined](three-after.png) |

With a six-hour forecast, a duet and twelve jackets, the weather
summary wraps beside the temperature. Scroll the jacket list to
see the last item. The forecast and playback status stay in view.
In a wide window the main shopping list still scrolls with the page.

The same fictional results in a 375 × 700 WebKitGTK window appear below.

| Before | After |
| --- | --- |
| ![The album runs off the bottom and playback status is hidden](forecast-shop-before.png) | ![All six hours, the first jacket and the full music card fit](forecast-shop-after.png) |

When a new result moves the shopping list to the rail, the jacket
you were reading stays in view. Press Tab to reach the list and use
the arrow keys to browse it. The heading, Dismiss button and
other cards stay in view. If a price update brings the list to the front,
it keeps the jacket you were reading in view.
Compare [before](earlier-shop-before.png)
and [after](earlier-shop-after.png) in the 375 × 700 GTK window with
12 fictional jackets.

When you dismiss the other card in the rail, the list grows and keeps
your place. These captures show the same 375 × 700 window after browsing
to the navy jacket and closing the music card.

| Before | After |
| --- | --- |
| ![The list jumps back to the olive jacket](jacket-dismiss-before.png) | ![The navy jacket stays in view](jacket-dismiss-after.png) |

In a narrow window, a shopping list that arrives last also scrolls
independently when there are three cards. You can read the care advice
and see what’s playing while browsing the jackets. Widening the
window moves scrolling to the page and keeps the current jacket in
view. Compare [before](narrow-shop-before.png)
and [after](narrow-shop-after.png) in the same GTK window.

With three results in the narrow window, the answer uses smaller type
so you can still see what’s playing while prices load. Compare
[before](care-before.png) and [after](care-after.png) in the 375 × 700
GTK window with fictional jackets. Longer answers still scroll in full.

When music shares the stage with two other results, closer line spacing
keeps the artists and album together. See the [wide dark window](credits-dark.png)
with two artists and a wrapped album name, and the [narrow light window](credits-light.png)
with both volume levels muted. These WebKit captures use fictional data.
Longer credits can still wrap and scroll.

In the wide window, a muted level can take two lines. The rail reduces
the space around the levels so the percentage, Undo and the last hour
of the forecast stay in view. See the 960 × 600 WebKit captures in
[light](muted-light.png) and [dark](muted-dark.png) mode.

With the desktop dependencies, WebKitGTK 6, Xvfb and D-Bus installed,
run these offline checks from the repository root. Both use an isolated
display, an in-memory settings backend and synthetic cards.

```sh
for width in '' '--narrow'; do
  GDK_BACKEND=x11 GSETTINGS_BACKEND=memory GSK_RENDERER=cairo \
    PYTHONPATH=clients/linux/desktop xvfb-run -a dbus-run-session -- \
    /usr/bin/python3 assets/linux/stage/check_window.py $width
done
```

The check exercises both themes, Dismiss, promotion of the previous card
and clearing the stage before a capture. It also checks that keyboard focus
stays on Undo when the volume card moves between the main area and the
earlier cards. If Undo becomes unavailable, focus moves to Dismiss on
that card. Moving the card never activates either button.

When you dismiss the card that has keyboard focus, the outline moves to
the next card in the rail, then the previous one if there is no next card.
If you dismiss the main card or the only card in the rail, focus moves to
the main card that remains. A refresh keeps focus on the card itself.
Holding Enter cannot dismiss another card. Press Tab to reach its first
button. Dismissing the last card hides the window.

The shopping list grows downwards from the top of the window. Compare
the [first result](shop-first.png) with the [completed list](shop-complete.png)
in WebKitGTK at 375 px. The jackets are fictional. The check follows
Dismiss from the loading state and the first item as more shops reply.

It then scrolls down a partial list with Dismiss focused.
More results and the final update must keep the same reading position
and focus. When a shop replaces an earlier result with a price and sizes,
the stage keeps the first visible product name at the same height in the window.
The check follows the sixth jacket as sizes wrap above it, including
when a price update brings the list back from the rail. A second list
in the same utterance must start at the top. Closing it must restore
the first list at the original offset, with keyboard focus on its article.
A temporary notice must be visible, then return the reader
to the same place when it expires. Closing it manually at the end of
the list keeps the last product in view and focuses the article.
The next request must start at the top.

On a full-page list, scroll to the end and watch the final jacket
as its sizes arrive. The new lines wrap upwards. Scrolling up or
adding a jacket leaves you where you were. If an older answer sits
below the list, the check aligns the last jacket with the bottom of
the window and verifies that it stays there.

In these 375 × 700 WebKitGTK captures, the last size used to fall
118 px below the window. Across both widths and themes the last size
stayed visible in 144 of 144 offline updates, up from 24 on 1ec563b1.

| Before | After |
| --- | --- |
| ![Only four tall sizes fit](page-sizes-before-light.png) | ![All twelve sizes fit through UK 26 Tall](page-sizes-after-light.png) |
| [Before in dark mode](page-sizes-before-dark.png) | [After in dark mode](page-sizes-after-dark.png) |

With two earlier cards, scroll to the last jacket at 960 × 600,
narrow the window to 375 × 700 and widen it again. The last row
should stay visible as scrolling switches between the page and the
list. Scroll back up to the seventh jacket and repeat. Its name
should stay in place. If the shop cuts the list to three jackets,
the compact list should start at the top with keyboard focus.

Across both themes on cloud WebKitGTK, the last row stayed visible
in 96 of 96 resizes, up from 66 on d7042d96. Starting wide and
narrowing put the last row 320 px below the list in all 24 attempts
before the fix. The twelve sample jackets are numbered 0 to 11.

| Before | After |
| --- | --- |
| ![The list cuts off jacket 9](resize-end-before-light.png) | ![Jacket 11 and its sizes fit](resize-end-after-light.png) |
| [Before in dark mode](resize-end-before-dark.png) | [After in dark mode](resize-end-after-dark.png) |

At the bottom of a compact list, new sizes can wrap onto a second line.
The list now keeps that line in view. When another shop adds a result,
the jacket you were reading stays in place. The fixture checks both
updates with keyboard focus on the list.

In 24 updates on cloud WebKitGTK at 375 × 700, the last row extended
32 px past the bottom every time before the fix. All 24 updates kept the
whole row visible afterwards. The jackets and prices are fictional.

| Before | After |
| --- | --- |
| ![Sizes L to XXL cut off](last-sizes-before-light.png) | ![All seven sizes visible](last-sizes-after-light.png) |
| [Before in dark mode](last-sizes-before-dark.png) | [After in dark mode](last-sizes-after-dark.png) |

Cards appear in place. An entrance slide used to replay when WebKit
moved a card out of the rail. Each time the reader returned to a list,
the sixth jacket crept up another 4 px. The check starts with a complete
list, scrolls to that jacket and follows Dismiss through a weather request.
Cancelling while Working is visible and closing the forecast must both
return focus to the list’s Dismiss button and keep the jacket within 1 px.
The check also follows the sixth name into the rail and verifies that
scrolling to the last or first jacket there changes where you return.
With an older answer below the list, Dismiss brings the last jacket
into view even if the answer fills another screen.

To simulate a lost connection, the fixture queues a music card and clears
the stage before WebKit responds. A late message must leave the window
hidden, the page empty and the paint timers clear. Replaying the same card
after reconnecting must show it again.

The fixture also delivers ten music cards in one JavaScript turn.
The stage keeps one in focus and eight in the rail. When a card leaves
the rail before its first paint, the page retires that update’s timer
without recording a paint or dismissing the card in the brain. Reusing
the card ID starts a new timer that a late eviction cannot remove.

If the oldest card has keyboard focus when it leaves a full rail, focus
moves to the remaining card nearest that end. Press Tab to reach its
first button. If you were using another card, your focus stays there.
The check covers two consecutive removals and a surviving button.

Dismiss and masking keep the WebKit view warm. On final quit the
desktop disconnects the stage callbacks and destroys the window. The
fixture drops its stage reference and checks that GTK and WebKit release
the window, view, ephemeral session and web context. These checks cover
the host process. A helper can still report a shutdown error separately.

The check measures 30 warm weather updates per theme after five warm-ups, from submission to the WebKit
paint callback. Use `--timings-only` with the previous layout to skip the
new positioning checks. Software rendering on Xvfb cannot establish the
installed app’s performance on Wayland.

### Quit diagnostics

To check the helper processes too, run this from the repository root
on Linux with the same GTK and WebKit packages as the window check.

```sh
xvfb-run -a dbus-run-session -- /usr/bin/python3 clients/linux/desktop/tests/quit_helpers.py
```

The default run checks Quit from the tray with fake services. To check
the same helper exits after the full stage and contrast checks in both
themes, run each width separately.

```sh
for width in wide narrow; do
    xvfb-run -a dbus-run-session -- /usr/bin/python3 \
        clients/linux/desktop/tests/quit_helpers.py --window "$width" || exit 1
done
```

The launcher needs util-linux `unshare` and unprivileged user namespaces.
It runs the fixture in a private PID namespace. On failure Linux cleans
up surviving helpers, even in separate process groups. The tray fixture
has 60 seconds to finish and the window fixture has 300. After collecting
the fixture process, the launcher polls every millisecond, counting even
helpers that had already finished. It reports SIGTERM and SIGKILL
separately because the app can stop its helpers that way. Other signals,
non-zero exit codes and waits over three seconds fail the check.

For each failed helper the launcher reports the PID in the private
namespace, the short Linux process name and either the exit code or
the signal number. For example, `pid 3 'sh' exit 139` means the shell
returned 139. It does not establish which process crashed or why.
The name comes from `/proc/<pid>/comm` before collection. Linux can
truncate it, and a sandbox wrapper can appear under its own name.
If that file is unavailable the check reports `unknown` and keeps the
status. It never reads command lines. A timeout includes any failures
already collected.

The launcher buffers fixture stderr in memory and replays it after
collecting the helpers or on failure. Either glibc diagnostic seen at
shutdown, `corrupted size vs. prev_size` or `corrupted double-linked list`,
fails the check even if every collected process exited successfully.
Read stderr for other warnings. A clean run cannot rule out an
intermittent failure on the installed desktop.

### Copying text across results

If a volume change arrives while you’re copying words from an answer,
the words stay highlighted as the answer moves beside or below the
new card. They stay selected when the newer card expires. You can
also keep a product name selected while a price update brings the
list back to the front.

| Wool care example | Before | After |
| --- | --- | --- |
| Light | [Answer](rail-selection-before-light.png) | [Selected words](rail-selection-after-light.png) |
| Dark | [Answer](rail-selection-before-dark.png) | [Selected words](rail-selection-after-dark.png) |

The stage restores the endpoints only on the original nodes. Selecting
other words or clearing the selection cancels the old highlight. WebKit
also clears it when you focus Dismiss. A selection spanning two cards
clears when one moves so it cannot include unrelated words.

In offline WebKit, selected words survived 120/120 moves to the rail
and 120/120 returns, up from zero in each direction on 37fbdc5d.
We checked answer text, product names and artist names in both themes
and widths. For each trial select words, show the volume result, check
the selection, select the same words again and dismiss volume from
the host. Compare the nodes, offsets and direction after each move.
See `check_rail_selection` in [the window check](check_window.py).

Volume acknowledgement took 39.5 / 57 ms, previously 38 / 60 ms
(median / p95 on cloud Xvfb). The median rose by 1.5 ms. Installed
timing and copying from the installed window remain unverified.

### Copying text after a speech notice

If “Please say one request” covers the result while you’re selecting
text, you can finish copying when the notice expires or you dismiss it.
WebKit used to lose the selection when the card moved into the hidden
rail. The stage keeps the selection endpoints on the original card.
Selecting the notice instead, getting a different result or clearing
the stage cancels restoration. A selection spanning the foreground
and an earlier card clears so it cannot grow to include the notice.

In the offline GTK window, the same words stayed selected in the same
direction in 72 of 72 trials, up from zero. The check covered expiry,
Dismiss and two successive notices in both themes at both widths.
See `check_notice_selection` in [the window check](check_window.py).

#### Returning to a button after a notice

In the wide window, move keyboard focus to Undo on an earlier
volume card, then let a speech notice expire. Previously the button
could still respond to Enter even though the entire card had scrolled
out of view. The stage now scrolls just the earlier results column to
show the focused button. It brings back the whole card when it fits.
This leaves the foreground result in place.

| Theme | Before | After |
| --- | --- | --- |
| Light | [Undo below the window](rail-control-before-light.png) | [Undo visible](rail-control-after-light.png) |
| Dark | [Undo below the window](rail-control-before-dark.png) | [Undo visible](rail-control-after-dark.png) |

Run [the window check](check_window.py) at its default width.
`check_rail_controls` checks both Undo and Dismiss when a notice expires,
follows another notice, replaces Working or gives way to a new result.
In the isolated 960 × 600 window both buttons returned in view in
16 of 16 cases across two themes, up from zero. The fixture checks
focus without activating the buttons.

#### Returning to a shopping list after a notice

Tab to an earlier list of jackets in the wide window and scroll down
inside it. When a speech notice expires, the same jacket should still
be in view. The focus outline shows which list the arrow keys scroll.
Previously the keys still worked, but the list was below the window.
Only the column of earlier results moves to reveal the list.

| Theme | Before | After |
| --- | --- | --- |
| Light | [List out of view](rail-control-before-light.png) | [List visible](rail-products-after-light.png) |
| Dark | [List out of view](rail-control-before-dark.png) | [List visible](rail-products-after-dark.png) |

Run [the window check](check_window.py) at its default width.
`check_rail_controls` repeats the four notice cases above partway down
the list and at its end. At 960 × 600 the same list had keyboard focus,
kept its exact scroll offset and was visible in 16 of 16 trials across
both themes, up from zero. All items in the screenshots are fictional.

#### Copying from an earlier card

You can also finish copying from an earlier result. For example, select
“dried mud” in the care answer while the volume card is in front. When
a speech notice covers both cards, WebKit has no active selection.
Dismiss the notice and the same words are selected again. Keyboard
focus returns to the volume card, leaving Undo alone.

| After Dismiss | Before | After |
| --- | --- | --- |
| Light | [Lost selection](rail-notice-before-light.png) | [Selected words](rail-notice-after-light.png) |
| Dark | [Lost selection](rail-notice-before-dark.png) | [Selected words](rail-notice-after-dark.png) |

The page keeps the original nodes, offsets and reading position. Choosing
text on the notice, removing the selected card, clearing the stage or
receiving another result cancels the saved selection. A late photo
error can also cover earlier results. The same rule applies when that
notice closes. No text goes to the host or clipboard.

For the offline comparison, select part of an answer, a product name
or an artist credit in the rail, alternating selection direction.
Show a speech notice, focus its Dismiss button and activate it. Check
both endpoints and the focused article. Run one warm-up and five trials
per kind in each theme and width, first at `02cb0e9a`, twice with the
fix and once more at `02cb0e9a`. See `check_covered_rail` in the
[window check](check_window.py) for expiry, replacement and cancellation.

On cloud WebKit, 120/120 selections survived Dismiss, up from 0/120.
Notice receipt to first callback took 6 / 15 ms, previously 9 / 16 ms
(median / p95). Acknowledgement took 25.5 / 44 ms, previously 27 / 41 ms.
The slower tail needs checking in the installed window.

#### Finding the selected line again

In a wide window, scroll down in the column of earlier results and
select “dried mud” in Care. A speech notice hides the column. When
the notice clears, the selection used to survive below the window.
The page now saves the line’s height relative to the top of the column.
This also works when a card above Care moves into the main area.

| After a notice replaces Working and expires | Before | After |
| --- | --- | --- |
| Light | [Care out of view](rail-scroll-before-light.png) | [Care in view](rail-scroll-after-light.png) |
| Dark | [Care out of view](rail-scroll-before-dark.png) | [Care in view](rail-scroll-after-dark.png) |

Run [the window check](check_window.py) at its default width.
`check_scrolled_rail_selection` checks expiry, Dismiss, consecutive
notices and a notice replacing Working in both themes. On cloud
WebKitGTK the line returned to 487 px in a 600 px window. Previously
it moved to 673 px. The check allows one pixel of rounding.

### Painted controls

Add `--contrast` to the window check above to test the try-on price,
provider credit and Dismiss icon, then the weather heading, Dismiss
icon and volume Undo label in both themes (GTK 4.10 or newer).
When a speech notice clears, the check also measures the Working
caption, badge and Dismiss icon.
`--timings-only` skips the try-on check. For each set of three targets,
the fixture asks WebKit for two in-memory images of its own synthetic
view. It hides the targets for the second image, preserving their layout
and the background beneath each one. It never reads the desktop,
connects to the running app or saves an image.

The check compares the relative luminance of matching pixels. It requires
at least eight pixels per target to reach a contrast ratio of 4.5 to 1
for text or 3 to 1 for the icon. This catches missing or faint controls
while allowing for antialiased edges. It cannot certify every glyph or
establish how the GNOME panel looks. On Xvfb the check passed at both
widths and at double scale on the narrow window. Reducing each target
to 4% opacity in turn caused the corresponding check to fail.

### Paint timings

The shared edge highlight uses two sharp inset lines. Removing the blur
there keeps the larger shadow under the main card. On the cloud CPU,
the same window check at 960 × 600 gave these results in milliseconds.
Each cell shows the median and p95 for 30 updates. The second pair ran
in reverse order.

| Theme | Before A | After A | Before B | After B |
| --- | ---: | ---: | ---: | ---: |
| Light | 84.0 / 175.9 | 26.7 / 39.1 | 86.7 / 206.1 | 30.5 / 52.3 |
| Dark | 136.3 / 331.1 | 25.5 / 40.9 | 72.3 / 122.9 | 30.4 / 237.3 |

The median fell in every pair. The second dark run had a slower p95.
On the ThinkPad with Wayland at 80a1f08, the weather card reached
33.4–33.6 ms median and 34.0–34.8 ms p95 across both themes and widths
([#313](https://github.com/sergiopesch/cachivache/issues/313)). These
are paint callbacks. The [contrast check](https://github.com/sergiopesch/cachivache/issues/324)
also passed on Wayland at c529171. On the ThinkPad, `WebKitWebProcess`
logged an intermittent heap warning when the narrow fixture shut down
([#359](https://github.com/sergiopesch/cachivache/issues/359)). The fixture
exited successfully. The cause remains open.
