# 0005. Quiet results and desktop placement

Proposed on 2026-12-18 for [#709](https://github.com/sergiopesch/cachivache/issues/709).
This specifies the Linux desktop behaviour. It does not enable an extension or change the installed app.

## What happens when a result arrives

For background delivery, leave the active app, keyboard focus and window stack alone. Add a small solid
dot to the existing top bar mark. Keep the microphone, mute and error state
legible. The menu has a stable **Show results (2)** row and a separate
**Show status** row. The number counts distinct live unread results. A stream
updates one entry. Working, retries and replays do not increment it. Use the
menu label as the accessible equivalent of the dot. Some indicator hosts
ignore overlays, so provide a marked icon variant and test the label without
the icon. No flashing, sound, toast or floating strip.

Keep the latest update per live card in memory, bounded by the stage's existing
limits and expiry rules. Preserve the current view and scroll position when
an unrelated result arrives. An already revealed result can refresh in its own
space without raising its window. Retire dismissed, expired or stopped cards
immediately. Drop the dot when no unread results remain. Hide on lock and
discard private previews. Never put speech, images, provider details or item
names into a new tray label, log or notification. If there is no indicator
host, keep the explicit results action available through the app launcher.
Do not substitute a notification.

| Event | Desktop response |
| --- | --- |
| Background feedback, refusal, cover update or replay | Leave the current app alone. Only update availability. |
| Ask for the weather, a web answer or jackets | Follow the asked-result policy below. A stream gets at most one reveal attempt. |
| Select Show results, or explicitly ask to open the results window | Try to reveal the selected or latest live result once. With no result, leave the desktop alone. |
| Ask to see the camera preview, studio or try-on window, including “take my picture” and “try this on” | Request space once for the necessary view. Studio replaces the camera in place. Try-on requires a visible provider notice. Finding clothes does not request a camera or try-on. |
| Select Show status | Reuse the status view if safe. Never open results as a side effect. |
| Start at login, reconnect, repeat a launcher invocation in background mode, or finish a task | Stay quiet. None of these renews an earlier request. |

**Decision on #709, 18 December.** Show the first result of a spoken
request once. This includes a direct answer, forecast, shopping list,
camera instructions, studio view or try-on notice. Working, retries,
background updates and replays stay quiet. A lookup grants no permission
to bring a browser forward.

For the interim GTK path (#714 and #720), the brain marks the first
requested result with `data.reveal_mono_us`, matching the live Working
card's ID and `data.accepted_mono_us`. The hub strips both marks from
replays. Consume the request once, including when it expires. Select
Results before showing the shared status window. Avoid requesting
activation. Until the extension can handle placement, GNOME decides
where this requested window appears and whether it gets focus. GTK
alone cannot promise the placement and focus guarantees below.

Use a trusted local action or a final, unambiguous user request from the
voice path. A model's card type, text, partial transcript or action label
cannot grant permission. Bind a one-use request to the view, task or card,
and current connection. Cancel it on Stop, timeout, mask, workspace change,
reload or loss of that connection. Never queue an automatic reveal for later
if space opens up. A blocked request leaves **No room · Try again** in the
menu. A successful reveal marks only the viewed results read. Preserve
keyboard focus unless the user explicitly activates the window.

Do not start a capture, arm a shutter, grant a permission or send a photo
because space was found. A hidden view cannot satisfy a required disclosure.
Keep the current visible-provider and capture-mask checks. Fail closed if a
required notice cannot be shown in time. A badge, an offscreen WebKit frame
and a placement reply are never proof the user saw it.

## Where a requested view can go

Use the active workspace and the requested monitor, otherwise the monitor of
the focused window, otherwise the primary monitor. Stay on that monitor.
Use compositor logical coordinates, including negative origins. Use the
current work area after panels and docks. Exclude visible windows including
dialogs, sticky windows, other Cachivache views and transient surfaces.
Ignore minimized and other-workspace windows unless visible here. Exclude
the reused view itself only after verifying its identity. Include decorations
and shadows in the bounds, round outwards and allow an 8 logical pixel gap
around blockers. Treat unknown bounds, fullscreen, overview, lock and stale
geometry as unavailable.

1. Keep a suitable unobstructed existing view where it is. Do not unminimize,
   move other apps, change workspaces or take focus on a result update.
2. On an explicit request, try the wide layout first, then the single column.
   Measure the actual outer rectangle for each supported layout. Reject a
   size that clips controls or the provider line. The example sizes below
   are synthetic outer bounds. GTK's default content size is insufficient.
3. For each size, try the top edge of the work area and every padded blocker
   bottom, highest first. At each height try right-aligning to the work area
   and each blocker’s left edge, rightmost first. Accept only fully contained
   boxes with zero intersection. Edge contact after padding is allowed.
   A highest, rightmost feasible box must meet one edge on each axis, so
   this includes interior gaps. If none fits, keep the result in the menu.
4. Revalidate before the first visible frame and on movement, resize, stacking,
   scale, monitor, panel or workspace changes. Withdraw the view on conflict.
   Never chase another window around the screen. A fresh request can retry.

Example on a single laptop with work area `(0, 32, 1366, 736)`, in logical
pixels. A padded editor occupying the left 960 pixels leaves 406. A 960 × 600
view cannot fit. A 375 × 700 view fits at `(991, 32)`. A full-width editor
leaves only the dot. On an 880 × 650 work area neither example fits, even
on an empty desktop. Keep controls readable instead of scaling them down.

Run `python3 assets/linux/stage/check_placement.py` for these cases, an
interior gap, negative origins and 1,000 seeded comparisons with exhaustive
search. This [offline example](../../assets/linux/stage/check_placement.py)
only selects rectangles from a snapshot. It cannot prevent races at map time.

## GNOME 50 on Wayland

[Claude’s read-only survey](https://github.com/sergiopesch/cachivache/issues/709#issuecomment-7855850835)
found one 1536 × 960 logical display at 1.25 scale. The work area was
unavailable, Shell introspection denied access and XWayland omitted native
windows. Do not infer an empty desktop from a partial list. The reported
card counts indicate opportunities to raise the stage, not observed focus
changes. Measure map and focus events directly.

GTK can keep a window hidden, update the indicator, measure content, reuse
a view and refrain from calling [present](https://docs.gtk.org/gtk4/method.Window.present.html).
It cannot enumerate every other application's frame or choose global
coordinates for a normal Wayland toplevel. A size request, a monitor's
bounds or a popup positioned relative to a parent cannot guarantee free
space. Mutter does not provide layer-shell here. For the extension, do not map first and move
afterwards. Without verified space, keep the requested result pending.

Sergio approved building a small Shell extension to own geometry and placement. Keep the
window list inside Shell. Use the current workspace's work area and visible
Meta windows, observing compositor changes. A private, versioned local
interface needs only a one-use request identifier, the named app view,
acceptable outer sizes and an explicit activation flag. Return a refusal
or a placement handle, then signal withdrawal. Allow cancellation. Verify
the sender and the target surface belong to this running app. No arbitrary
window IDs, scripts, commands, screen contents, titles or general window
control. Discard pending requests and placements on disconnect or disable.

**Launch boundary (#709).** The [desktop launcher check](../../clients/linux/desktop/shell/README.md#the-desktop-launcher-and-an-existing-app)
covers a primary process started by the helper. An already running app
keeps its tray and receives no placement authority. A forwarded launch
cannot upgrade it. A separate login or app-grid start still needs a
trusted launch path before it can use Shell placement.

**Feasibility gate.** A Shell window-created signal or a call to move a
Meta window alone does not prove that the first frame stayed hidden or
focus was preserved. Before using a GTK toplevel, demonstrate that Shell
can identify it, prevent premature display and activation, verify the final
bounds and withdraw it before overlap. If this cannot be guaranteed, do
not reveal it. A Shell-owned, non-focusable indicator is sufficient for the
waiting state. Installing or enabling it on the ThinkPad requires separate
approval from Sergio and a planned logout and login. No changes to GNOME settings are part of this proposal.

## Implementation and verification

- **Codex, desktop.** Separate delivery from visibility in
  `cachivache_desktop/stage_page.py` and `stage_window.py`. Today a WebKit
  `shown` message can trigger `window.present()`. Queue by live ID before
  rendering hidden results. Discard callbacks from retired links before
  processing a card, disconnect or mask. Clear hidden content before
  acknowledging a mask on its originating connection.
- **Codex, app and tray.** In `app.py`, gate status presentation from
  `do_command_line`, tray activation and the missing-supervisor fallback.
  Route unsolicited errors to the existing status indicator. Add the
  explicit menu action in `menu.py` and update `tray.py`. Recheck fallback
  behaviour when GTK, the panel host or WebKit is absent.
- **Claude, voice and client.** Coordinate explicit reveal intent, fallback
  notifications and browser reuse. Opening an existing tab can also raise
  a browser. Decline if reuse without unwanted activation is uncertain.
  A lookup alone must never launch a browser. Keep the existing safety,
  confirmation and dry-run boundaries.
- **Replay checks.** Count mapped windows, raises and focus changes per
  request, including transient frames. Expect zero without permission.
  For explicit requests check one view at most, zero covered pixels on
  every frame, no focus transfer without activation, no delayed reveal
  after cancellation, and no disclosure acknowledgement while hidden.
  Include a maximized app, a moving dialog, fractional scale, lock/unlock,
  a missing helper and reconnect. Measure acceptance to indicator and
  explicit reveal to visible paint separately from the existing #506 data.
