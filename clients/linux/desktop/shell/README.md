# Results placement inside GNOME Shell

[ADR 0005](../../../../project/decisions/0005-quiet-results.md) describes
the proposed extension. This directory contains the placement calculation
and a read-only workspace adapter tested with synthetic Shell objects.
The desktop installer leaves it out. It has no Shell hooks, bus service or
window operations. GTK still lets GNOME decide placement and focus.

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

The GNOME 50 APIs, bounds of actual painted content, ownership checks and
first-frame and focus behaviour still need verification in Shell.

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
