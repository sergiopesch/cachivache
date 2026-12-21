# North Star: wardrobe try-on demo

- Stage: 3 to 7 (ADR 0004)
- Status: open (steps claimed separately through issues)
- Agent: claude (A to D), codex (E to G)
- Branch: one per step, `agent/<agent>/<topic>`
- Paths in scope: `protocol/` (card schemas), `src/freefall/server/` and `src/freefall/tools/`
  (stage hub and card publisher on a separate `/v1/stage` endpoint; `/v1/session` and upstream
  clients untouched), `tests/` (brain CI collects only `tests/`, so stage, hub and
  profile tests live there), `clients/linux/src/` and `clients/core/src/transport.rs` plus its caller in
  `clients/core/src/runner.rs` (an optional handshake header for the launch credential, kept in its
  own commit; `/v1/session` schema unchanged), `clients/linux/desktop/` (stage window),
  `src/freefall/stylist/`, `src/freefall/shop/`, `src/freefall/tryon/` (laptop try-on adapters, inside the installed `freefall` package), `gpu-worker/` (new, Codex),
  `scripts/linux/keys.sh` and `scripts/linux/with-keys.sh` (each provider step adds its key: Channel3
  in C, FASHN and Gemini in D, the GPU provider in E, a matting provider in B only if the local model fails its checks); for step B's local matting,
  `pyproject.toml` (a `matting` optional extra with ONNX Runtime for the Python versions the
  ThinkPad runs) and `clients/linux/desktop/install.sh` (installs that extra in the app's `.venv`
  and fetches the matting weights at user level into `models/`, per `project/LOCAL-LAYOUT.md`)

Codex tested the [stalled trial channel](../../clients/linux/desktop/README.md#stalled-trial-channel)
on `agent/codex/notice-stall` (#926, #709). All 16 stalls closed
the writer and stopped the simulated watch. Eight fresh requests
succeeded. Next, check withdrawal if GTK never reports a paint
after the exchange succeeds. Installed visibility still uses GTK.

Codex merged [the deadline on the writer socket](../../clients/linux/desktop/README.md#the-deadline-on-the-writer-socket)
in #985. GJS accepted all 200 fresh replies and refused all 200
at the cutoff.

Codex merged the [deadline for each notice](../../clients/linux/desktop/README.md#deadline-for-each-notice)
in #983. The launcher counts routing time against the task limit
and starts the paint limit just before publication.

Codex merged [launcher socket loss](../../clients/linux/desktop/README.md#launcher-socket-loss-with-a-live-writer)
in #981. Even with a live writer, 0/100 queued approvals survived
a disconnect, down from 100/100.

Codex merged [supervised brain startup](../../clients/linux/desktop/README.md#supervised-brain-startup)
in #979. All 96 fresh jobs ran once and none of 192 interrupted
or invalid requests started.

Codex merged [publisher disconnect after paint](../../clients/linux/desktop/README.md#publisher-disconnect-after-paint)
in #977. All 20 disconnects dismissed the notice and all 20
fresh sessions retried once on the same stage.

Codex merged the [launch header test](../../clients/linux/desktop/README.md#launch-header-and-other-clients)
in #975. All 56 requests without a matching header stopped.
All 28 original jobs ran once.

Codex merged [Stop after paint](../../clients/linux/desktop/README.md#stop-after-paint)
in #973. All 20 Stops dismissed the pending notice and all 20 retries ran once.

Codex merged [notice pipe cleanup](../../clients/linux/desktop/README.md#closing-the-notice-pipe)
in #971. File descriptor counts returned to baseline after 500
cancellations and 500 reads.

Codex merged [job start without a pause after shown](../../clients/linux/desktop/README.md#job-start-without-a-pause-after-shown)
in #969. All 100 fresh jobs ran and all 220 invalid requests stayed blocked.

Codex merged [independent GTK rendering](../../clients/linux/desktop/README.md#gtk-paint-before-writer-dispatch)
in #967. Both dispatch orders passed in 20 sessions. All 20 early
paints after overlap stayed blocked. All following fresh jobs ran.

Codex merged [overlap before the socket handler runs](../../clients/linux/desktop/README.md#overlap-before-the-socket-handler-runs)
in #965. Shell kept the first watch through uncovering. All 20
queued overlaps stayed blocked and all 20 following jobs ran.

Codex merged [starting the watch from publication](../../clients/linux/desktop/README.md#starting-the-watch-from-publication)
in #963. Shell received no advance request from GTK. All 80 fresh
jobs started and all 200 invalid requests stayed blocked.

Codex merged [covered notices in supervised sessions](../../clients/linux/desktop/README.md#notices-painted-under-a-pinned-window)
in #961. All 40 hidden notices stayed blocked even after uncovering
and a raw GTK reply.

Codex tested [launcher recovery](../../clients/linux/desktop/README.md#recovering-from-launcher-disconnection)
in #959 (#926, #709). Losing the auxiliary connection after the
PID check blocked both jobs even with the pipe open. Only a fresh
notice could start work after reconnection.

Codex tested [supervised brain sessions in private GNOME](../../clients/linux/desktop/README.md#a-supervised-brain-session-in-private-gnome)
in #957 (#926, #709). All 20 sessions rejected a covered job
and accepted a fresh one after uncovering.

Codex tested [publication identities on the private job channel](../../clients/linux/desktop/README.md#transferring-the-publication-identity)
in #955 (#926, #709). The session paths sent their actual IDs and
acknowledgements alongside the pipe writer. In separate GNOME trials
Shell checked the identity against GTK paint.

Codex tested [checks bound at publication](../../clients/linux/desktop/README.md#binding-a-check-at-publication)
in #953 (#926, #709). After a socket paint reply, both offline session
paths started with fresh evidence and refused six failures each.

Codex tested [ownership changes between checks](../../clients/linux/desktop/README.md#ownership-changes-between-checks)
in #951 (#926, #709). A change delivered after the hub verified
the launcher still blocked the queued job when the original owner
returned.

Codex tested [Shell identity under the desktop supervisor](../../clients/linux/desktop/README.md#shell-identity-under-the-desktop-supervisor)
in #949 (#926, #709). The hub checked the Shell bus owner
independently of GTK. Replacing a private alias on the same PID
blocked queued jobs while the old connection stayed alive.

Codex tested [one pipe per notice](../../clients/linux/desktop/README.md#one-pipe-per-notice)
in #947 (#926, #709). The private Shell withdrew 20/20 covered
jobs and allowed all 20 fresh requests on the same connections.

Codex bound [out-of-order notice checks](../../clients/linux/desktop/README.md#out-of-order-notice-replies)
to each publication in #945 (#926, #709). In six socket trials,
either job could lose its evidence without blocking the other.

Codex fixed [superseded notices](../../clients/linux/desktop/README.md#a-new-request-before-a-notice-is-confirmed)
in #943 (#926, #709). Clearing a pending request now ends its wait
quietly, including a clear that wins the race with timeout dismissal.

Codex tested [repeated notices on one hub](../../clients/linux/desktop/README.md#repeating-notices-on-one-hub)
in #941 (#926, #709). All 80 fresh jobs started and all 240 invalid
ones stopped in the private fixture. The installed check remains open.

Codex tested a [separate hub process](../../clients/linux/desktop/README.md#checking-a-notice-in-a-separate-hub-process)
in #939 (#926, #709). One pipe per update kept 40/40 fresh starts
and blocked 120/120 invalid ones.

Codex tested [coverage after the socket reply](../../clients/linux/desktop/README.md#covering-a-notice-after-the-socket-reply)
in #937 (#926, #709). The private fixture blocked
20/20 interrupted notices after uncovering and kept 20/20 fresh.

Codex checked [confirmations on the stage socket](../../clients/linux/desktop/README.md#checking-confirmations-on-the-stage-socket)
in #935 (#926, #709). The brain accepted
20/20 fresh replies once and rejected all 20 from late connections.

Codex tested [withdrawal after GTK accepted](../../clients/linux/desktop/README.md#withdrawing-after-gtk-accepts-the-reply)
in #933 (#926, #709). Shell recorded 20/20
fresh notices, 0/20 covered and 0/20 late.

Codex tested [private notice pipes](../../clients/linux/desktop/README.md#checking-the-notice-launcher)
in #931 (#926, #709). Rechecking the launcher
on the bus blocked 20/20 replies when GTK had yet to process peer
loss. All 20 replacements worked once.

Codex tested [withdrawal during delivery](../../clients/linux/desktop/README.md#withdrawing-a-reply-already-in-the-pipe)
in #929 (#926, #709). The private fixture
rejected 20/20 buffered positives after overlap. All 20 fresh
replies passed.

Codex tested [a final Shell check](../../clients/linux/desktop/README.md#rechecking-a-queued-notice-with-shell)
in #927 (#926, #709). Even without a
withdrawal signal to GTK, the fixture rejected 40 hidden callbacks
and 40 stale or missing replies. All 20 fresh notices passed.

Codex tested [a pinned window over active Results](../../clients/linux/desktop/README.md#an-always-on-top-window-over-active-results)
in #924 (#709). GTK confirmed 20 delayed
replies and 20 new notices under cover. The separate Shell guard
withdrew all 20 plans by the first fully covered paint.

Codex tested the [app menu over Results](../../clients/linux/desktop/README.md#opening-the-app-menu-over-results)
in #922 (#709). GTK kept focus while the menu
overlapped text. The host now blocks all 60 interrupted checks and
waits for the menu to close before starting new ones.

Codex checked [partly covered Results](../../clients/linux/desktop/README.md#covering-the-disclosure-while-leaving-the-title-bar-exposed)
in #920 (#709). Requiring Wayland activation
on both GTK ticks blocked 20/20 delayed confirmations. When a
[spoken request arrives behind another app](../../clients/linux/desktop/README.md#a-spoken-request-while-another-app-has-focus),
the initial samples now wait for activation. Switching back confirmed
20/20 live notices and 0/20 withdrawn ones.

Codex checked [covered Results](../../clients/linux/desktop/README.md#covering-results-with-another-window)
in #918 (#709). The desktop blocked
20/20 delayed replies behind an opaque window.

Codex timed [notice redraws](../../clients/linux/desktop/README.md#timing-the-notice-redraw)
in #916 (#709). A surface redraw saved CPU
on Cairo but confirmed 5/5 hidden camera notices on GL. Kept the
WebView redraw.

Codex checked [minimised Results](../../clients/linux/desktop/README.md#minimising-results)
in #914 (#709). GTK kept reporting a mapped
window. Requiring frame progress blocked all 10 delayed confirmations.
All 320 visible notices confirmed after waiting out the first GTK
frame.

Codex fixed [late notice confirmations](../../clients/linux/desktop/README.md#interrupted-visibility-checks)
in #912 (#709). Reopening or resizing Results
blocked 12/12 delayed confirmations. Removing provider shadows
did not reliably speed up the switch.

Codex timed the [first switch](../../clients/linux/desktop/README.md#timing-the-first-switch-on-a-fresh-desktop)
in #910 (#709). The second app on the same
software desktop reached GTK layout sooner in 20/20 rounds. Reusing
only Shell's shader cache helped in all 20 comparisons too.

Codex checked [Status page switches](../../clients/linux/desktop/README.md#switching-from-status-to-results)
in #908 (#709). With #906, both the tray action and Results button kept
the shared window open. All 80 tall notices confirmed, with no
confirmations for clipped or withdrawn notices.

Codex checked [resized notices](../../clients/linux/desktop/README.md#reopening-at-a-different-height)
in #906 (#709). Wait for GTK layout after mapping,
including when a notice replaces a just-opened answer. On private GNOME
48.7, tall confirmations rose from 48/160 to 160/160. Short confirmations
fell from seven to zero.

Codex compared [first notice timings](../../clients/linux/desktop/README.md#timing-the-first-notice)
in #904 (#709). In 40 private GNOME 48.7 pairs,
preparing GTK during page load improved time to mapping but pushed
confirmation p95 from 124.78 to 155.04 ms. Keep the on-demand window.
All 40 first opens in a separate trace waited for a nonzero viewport.

Codex checked [notice visibility](../../clients/linux/desktop/README.md#notice-visibility-on-wayland)
in #902 (#709). Waiting for native mapping and
a nonzero viewport before the two visibility checks raised confirmations
from 52/80 to 80/80 on private GNOME 48.7 and 50.2. Confirmations took
longer.

Codex split Show results and Show status in #900
(#709). The shared window opens on the requested page. A fresh heading
check after Wayland mapping cleared the unread dot in 40/40 rapid opens,
up from 30/40 in the first implementation. Provider notices still need
their own visible paint.

Codex tested [opening the first unread answer](../../clients/linux/desktop/shell/README.md#opening-the-first-unread-answer)
in #898 (#709). Following #895, dropping the
body font shortened first tray delivery but slowed opening from
31.81/44.43 to 37.58/48.60 ms (median/p95, 20 private GNOME 50.2 pairs).
Kept the stylesheet. Check both paths when testing startup changes.

Codex measured [background tray notifications](../../clients/linux/desktop/shell/README.md#timing-the-tray-update)
in #893 (#709). On private GNOME 50.2 both icon signals arrived
within 16 ms for 8/20 first answers and 20/20 repeats.
Panel paint remains unmeasured.

Codex tested [overlap before confirmation](../../clients/linux/desktop/shell/README.md#headless-wayland-check)
in #891 (#709). In 40/40 private GNOME 48.7
and 50.2 runs, a one-pixel overlap hid the result by the first
overlapping paint. The centre stopped receiving pointer picks and
all cards stayed unread.

Codex tested [WebKit cancellation](../../clients/linux/desktop/shell/README.md#headless-wayland-check)
in #889 (#709). After WebKit observed the
headings but before Shell confirmed placement, Stop kept every answer
unread in 20/20 private GNOME 50.2 trials and 4/4 on 48.7. No installed
changes.

Codex checked [headless GNOME 50.2](../../clients/linux/desktop/shell/README.md#headless-wayland-check)
in #887 (#709). A newly mapped GTK result took focus
by the first frame in 20/20 runs. The Shell label kept focus on the
other window and withdrew before overlap. Keep the tray path installed.
Launch and restart stayed quiet with an empty configuration.

In #885 Codex checked [visible replacement](../../clients/linux/desktop/shell/README.md#disable-and-re-enable-in-a-private-shell).
A fresh request cleared the old label and its accessible text. Its
answer survived a replay of the old Stop while both cards stayed unread.
In #883 stage dismissal and masking cleared a visible Shell label,
its accessible text and the tray count.

Codex is checking delayed reveal requests after a Shell helper
reconnect on `agent/codex/reveal-binding` (#709). Private bus and
synthetic labels only. No installed app integration.

Codex is checking expiry between dispatch and placement on
`agent/codex/queued-expiry` (#709). Exercise a delayed private
GTK signal, replay and a fresh result on the same binding.

Codex measured request to first opaque paint in #847. On
`agent/codex/first-frame` (#709), allocating the transparent
label immediately left the next layout pass for text. The first
paint passed in 40/40 headless trials. See the [measurements](../NORTH-STAR.md).
Both p95 times still exceed 16 ms. Installed checks remain open.

Codex is testing a full workspace on `agent/codex/space-replay`
(#709). Restore the synthetic window and check that only a new
request can use the space.

Codex is checking whether the Linux reader still offers a cached
picture after stream interruption on `agent/codex/stream-stop`
(#709). Use an isolated PipeWire daemon and synthetic pixels only.

Codex is comparing synthetic headless compositor paints with stream
timestamps on `agent/codex/paint-time` (#709). Isolated software
renderer and private bus only. No live desktop or mask acknowledgement.

Codex is checking timestamps through a private PipeWire stream on
`agent/codex/stream-time` (#709), following #817. Synthetic pixels
only. No portal, desktop capture or mask acknowledgement.

Codex is checking queued PipeWire frame validity across the mask
boundary on `agent/codex/frame-validity` (#709), following #813.
Use synthetic buffers only. No capture acknowledgement.

Codex is checking synthetic compositor pixels after Stop and Mask on
`agent/codex/frame-check` (#709), following #809. Disposable Shell
sessions only. No app integration or capture acknowledgement.

Codex is checking what remains of a retired label in the Shell
accessibility tree on `agent/codex/mask-label` (#709), following
#807. Use synthetic results in a disposable session only.

Codex is checking Stop and capture mask from the verified app on
`agent/codex/reveal-cancel` (#709), following #805. Retire pending
and visible labels and reject delayed requests on a private bus.

Codex is binding one-use requests to the current result and its
expiry on `agent/codex/reveal-expiry` (#709), following #801.
Check pending and visible labels in isolated Shell sessions.

Codex is checking one-use reveal requests from the verified desktop
process on `agent/codex/reveal-once` (#709), following #799. Reject
replayed or misdirected requests before reading desktop geometry.
The fixture stays on a disposable bus.

Codex is testing the desktop launcher on a private Shell bus on
`agent/codex/app-launch` (#709), following #796. Check the actual
background entry point, a forwarded invocation and a replacement
owner. No changes to the installed app or desktop settings.

Codex is binding the offline Shell session to the launched
fixture on `agent/codex/surface-launch` (#709), following #794.
Require the bus owner's process to match the trusted child and
reject late replies after cancellation. No installed changes.

Codex is testing placement across two monitors on
`agent/codex/mixed-scale` (#709), following #790. Check that a
window on the neighbouring monitor still blocks the label when its
shadow crosses the boundary. Use only an isolated compositor.

Codex is checking fractional scale placement on
`agent/codex/surface-scale` (#709), following #788. Exercise
the synthetic Shell label at 125% in an isolated compositor.
Keep the prototype separate from the installed app.

Codex is testing withdrawal on overview and session lock on
`agent/codex/surface-privacy` (#709), following #786. Check
pending and visible labels offline, including a return to the
desktop before paint. Keep the prototype disconnected.

Codex is checking loss of the app connection and helper disable
on `agent/codex/surface-owner` (#709), following #784. Retire
both pending and visible labels in a private Shell session. Keep
the prototype separate from the installed app.

Codex is testing cancellation before a Shell surface appears on
`agent/codex/surface-cancel` (#709), following #780. A Stop or
workspace change must invalidate the placement even if the original
workspace returns before paint. Keep the prototype disconnected.

Codex is binding the Shell paint guard to the current request on
`agent/codex/guard-owner` (#709). Exercise replacement and stale
callbacks in the offline fixture. Keep the extension disconnected.

Codex is binding withdrawal to one request on
`agent/codex/withdrawal-id` (#709). Replay a delayed withdrawal
against the same GTK window on the private cloud display.

Codex is checking that GTK retires the masked Wayland surface on
`agent/codex/retire-view` (#709). Verify quiet updates after withdrawal
with only the cloud fixture and its own synthetic windows.

Codex is testing withdrawal before a conflicting frame on
`agent/codex/before-paint` (#709). Only the isolated Shell fixture
may mask its own synthetic results window. No installation.

Codex is checking in-place reuse of the already mapped GTK view on
`agent/codex/reuse-window` (#709). Refuse moves or new maps in the
Shell check and measure focus on an isolated Wayland display.

Codex is tracking which live results have been viewed on
`agent/codex/unread-results` (#709). Keep background updates quiet
and check with synthetic cards on an isolated display.

Codex is marking available results in the existing top bar icon on
`agent/codex/quiet-indicator` (#709). Check focus and window maps on
an isolated display and keep the installed and standalone themes in sync.

Codex is designing quiet results and desktop-aware placement on
`agent/codex/quiet-results` (#709). Scope includes a proposed decision
in `project/decisions/` and offline placement examples.

Codex is checking that the camera stays closed until its card is visible
on `agent/codex/camera-visible` (#709, #526).

Codex is implementing the Shell extension's placement calculation
and revalidation on `agent/codex/shell-placement` (#709). Test with
synthetic window bounds only. No installation or enablement.

Codex is building the Shell workspace snapshot for #709 on
`agent/codex/shell-snapshot`. Check the placement path with synthetic
actors and work areas. Keep window data in Shell. No installation.

Codex is checking the identity of the shared GTK results window for
#709 on `agent/codex/shell-target`. Use an isolated cloud display and
private bus. No installation or changes to the user's session.

Codex is keeping service failures and unavailable controls quiet
on `agent/codex/quiet-errors` (#709). Retain explicit status access
and check the desktop fallbacks on a private bus.

Codex is checking delayed card actions across Stop and replay on
`agent/codex/stage-clicks` (#506, #261).

Codex is checking desktop callbacks across stage reloads on
`agent/codex/stage-reload` (#506).

Codex is checking keyboard focus in the earlier results after a notice
on `agent/codex/rail-control` (#506, #261).

Codex is checking quiet delivery inside the status window on
`agent/codex/passive-stage` (#709).

Codex is checking keyboard navigation in earlier shopping results
after a notice on `agent/codex/rail-products` (#506, #261).

Codex is measuring the first Working card after startup separately
from warm requests on `agent/codex/working-first` (#506, #261).

Codex is checking the reading position in a scrolled rail through
speech notices on `agent/codex/rail-scroll` (#506, #261).

Codex is checking how often every picture is ready at a first callback
within 16 ms on `agent/codex/picture-deadline` (#506).

Codex is checking selected text in earlier results through speech
notices on `agent/codex/rail-notice` (#506, #261).

Codex is measuring the Working card on an empty stage and beside a
shopping list on `agent/codex/working-paint` (#506, #261).

Codex is checking selected text when a visible card moves between the
main result and the rail on `agent/codex/rail-selection` (#506).

Codex is measuring studio preview paint after the camera step on
`agent/codex/studio-paint` (#526, #506).

Codex is measuring time from WebKit receiving a try-on result to the
picture joining the card on `agent/codex/tryon-attachment` (#538, #506).

Codex is checking the second glibc shutdown diagnostic in the Linux
Quit fixture on `agent/codex/quit-linked-list` (#261, #506).

Codex is identifying unsuccessful helper exits in the standalone Linux
Quit check on `agent/codex/quit-helper-names` (#261).

Codex is checking the last jacket across window resizes on
`agent/codex/shop-end-resize` (#506).

Codex is checking late sizes at the bottom of a full-page shopping
list on `agent/codex/shop-page-end` (#506).

Codex is checking selected product names as prices and sizes arrive
on `agent/codex/shop-offer` (#506).

Codex is summarising stage timings and picture counts offline
on `agent/codex/stage-paint-report` (#506).

Codex is checking Dismiss during camera hints and countdowns
on `agent/codex/pose-dismiss` (#506).

Codex is checking keyboard focus during dry-run pose guidance
on `agent/codex/pose-focus` (#506).

Codex is checking window focus during streaming answers and picture
updates on `agent/codex/stage-stream-focus` (#506).

Codex is checking selected text when a speech notice covers a result
on `agent/codex/stage-notice-selection` (#506).

Codex is checking the individual Dismiss button and late card updates
on `agent/codex/stage-card-dismiss` (#506).

Codex is checking the GTK window close control and late stage updates
on `agent/codex/stage-window-close` (#506).

Codex is checking selected text as shops add and replace products in
the Linux stage on `agent/codex/shop-stream-selection` (#506).

Codex is checking first-frame picture counts on fresh and updated shop
lists in the offline WebKit fixture on `agent/codex/shop-frame-check` (#506).

Codex is measuring the cost of painting late shop pictures in the Linux
stage on `agent/codex/shop-paint-cost` (#506).

Codex is checking selected text as answers grow in the Linux stage and
offline WebKit fixture on `agent/codex/answer-selection` (#506).

Codex is checking selection and focus as album art arrives in the Linux stage
on `agent/codex/stage-cover-selection` with offline fixtures (#506).

Codex is checking results after scrolling while Working is visible on
`agent/codex/stage-working-scroll` in the Linux stage and offline fixture (#506).

Codex is checking late pictures on a ready shopping list on
`agent/codex/shop-picture-refresh` in the Linux stage and offline fixture (#506).

Codex is checking new results after a long answer on
`agent/codex/stage-next-result` in the Linux stage and offline fixture (#506).

Codex is checking size updates at the end of the shopping list on
`agent/codex/shop-last-sizes` in the Linux stage and offline fixture (#506).

Codex is checking fresh shop pictures at the first WebKit frame on
`agent/codex/shop-first-paint` in the Linux stage and offline fixture (#506).

Codex is measuring paint time as long answers arrive on
`agent/codex/answer-paint` in the Linux stage and offline fixture (#506).

Codex is shortening speech refusal prompts on `agent/codex/speech-prompts`
in the stage publisher, session tests and WebKit fixture (#506).

Codex is checking forecasts beside music and care advice for #506 on
`agent/codex/forecast-care` in the Linux stage and offline fixture.

Codex is checking the loading placeholder against the final card on
`agent/codex/pending-position` in the Linux stage and offline fixture (#506).

Codex is checking search failure prompts on `agent/codex/search-prompts`
in the search tools, stage publisher and tests (#506).

Codex is measuring WebKit frame intervals for #506 on
`agent/codex/stage-frame-gap` in the desktop stage, tests and offline fixture.

Codex is checking late window openings after Stop for #506 on
`agent/codex/stage-cancel-show` in the desktop stage and offline fixture.

Codex is checking the foreground width after a photo fails in the rail
on `agent/codex/rail-photo-width` in the Linux stage and offline fixture (#506).

Codex is checking keyboard focus after a late photo failure for #506 on
`agent/codex/photo-notice-focus` in the stage and offline WebKit fixture.

Codex is timing the last visible card after Stop for #506 on
`agent/codex/stage-last-dismiss` in the Linux stage host and offline checks.

Codex is checking whether closing another result loses the current jacket
on `agent/codex/shop-after-dismiss` in the stage and WebKit fixture (#506).

Codex is checking the current jacket as the list moves into the rail
on `agent/codex/shop-to-rail` in the stage and offline fixture (#506).

Codex is testing longer care answers beside music and twelve jackets
for #506 on `agent/codex/care-answer` in the stage and offline fixture.

Codex is checking shopping results arriving last in the narrow stage
for #506 on `agent/codex/narrow-jackets` in the stage and offline fixture.

Codex is measuring the provider notice and preview positions for #538
on `agent/codex/tryon-position` in the stage and offline fixture.

Codex is checking earlier shopping lists beside music and answers for
#506 on `agent/codex/shop-rail` in the desktop stage and offline fixture.

Codex is testing the wide rail beside long answers and shopping lists
for #506 on `agent/codex/visible-rail` in the stage and offline fixture.

Codex is checking the visibility of try-on credits and failed image notices
for #538 on `agent/codex/tryon-credit` in the stage and offline fixture.

Codex is overlapping priced product pictures with the shop search
for #506 on `agent/codex/speed-shop-pictures` in the session, shop
thumbnail queue and offline tests.

Codex is measuring WebKit helper lifetimes at shutdown for #506 on
`agent/codex/stage-quit` in the desktop stage and its offline checks.

Codex is fitting longer music credits alongside two other cards for
#436 on `agent/codex/track-credits` in the stage and its WebKit checks.

Codex owns the remaining offline wardrobe and choice previews for #261
on `agent/codex/wardrobe-sheet` in `assets/linux/stage/`.

Codex is checking paint timers on rail eviction for #261 on
`agent/codex/rail-timers` in the desktop stage and its offline fixtures.

Codex is checking Ubuntu AppIndicators icon lookup for #261 on
`agent/codex/panel-icons` using an isolated GNOME panel.

Codex is comparing the stage cards before and after the design changes
on `agent/codex/card-comparison` in `assets/linux/stage/` for #436.

Codex is checking loaded product thumbnails at paint for #436 on
`agent/codex/thumbnail-count` in the desktop stage and offline fixtures.

Codex is keeping the current product in view when prices and sizes arrive
on `agent/codex/product-anchor` for #436 in the stage and offline fixtures.

Codex is measuring when fresh shop pictures first appear for #506 on
`agent/codex/first-frame-pictures` in the desktop stage and offline fixture.

Codex is checking repeated and cached pictures for #436 and #506 in
`src/freefall/shop/thumbs.py` and offline tests on `agent/codex/shared-shop-pictures`.

Codex is checking fresh JPEG readiness at the first frame for #436 and
#506 on `agent/codex/picture-ready` in the stage and offline checks.

Codex is checking final WebKit stage cleanup for #261 on
`agent/codex/stage-release` in the desktop host, offline window check
and synthetic WebGL viewer probe (#180).

Codex is checking refusals that replace Working in the Linux stage
and its WebKit fixture on `agent/codex/refusal-position` (#506).

Codex is checking the position of Working, the result heading and Dismiss
on `agent/codex/working-position` in the desktop stage and offline fixture
for #436 and #506.

Codex is checking the pose countdown and Studio view positions for #526
on `agent/codex/studio-position` in the desktop stage and GTK fixture.

Codex is checking failed studio JPEGs on `agent/codex/studio-decode`
for #526 in the stage renderer and the offline WebKit fixture.

Codex is building the private studio profile card for #526 in the Linux
stage on `agent/codex/studio-view` with synthetic WebKit checks.

Codex is confirming the visible provider notice before upload for #538
on `agent/codex/stage-shown` in the desktop stage, link and offline tests.

Codex is drawing the private try-on card and checking its picture count
on `agent/codex/tryon-card` for #538 in the desktop stage and offline checks.

Codex is checking Working above a scrolled result for #436 and #506 on
`agent/codex/working-scroll` in the stage and its offline WebKit fixture.

## Demo story

Basic actions first (music on through Spotify's API, volume down), then "take my picture" builds
the spinnable studio avatar, then "I need to upgrade my wardrobe, my shops are Burberry, Zara and
Uniqlo, I'm 30, what do you recommend I try?". No voice back; only actions and cards, fast. The
best models and budget go to the clothing part. Step 1 integrations belong to the build thread.

## Outcome

Sergio says "help me update my wardrobe, my top three brands are Burberry, Zara and Uniqlo" and,
without touching anything, sees product cards, three outfits tried on his photo, and each garment
draped on his spinnable 3D avatar, on the ThinkPad, fast. See ADR 0004 for the design.

## Steps

Codex is checking that growing answers keep the first line and Dismiss
in place for #436 on `agent/codex/steady-answers` in the Linux stage
and its offline fixture.

Codex is checking muted volume changes alongside music and weather for
#436 on `agent/codex/mute-layout` in the Linux stage and offline fixture.

Codex is checking that superseded speech notices stay dismissed for #436
on `agent/codex/notice-supersession` in the Linux stage and offline fixture.

Codex is measuring working card acceptance to paint for #436 on
`agent/codex/working-latency` in the Linux stage and offline tests.

Codex is isolating the synthetic desktop services used by the tray and
window checks for #261 on `agent/codex/desktop-fixtures`.

Codex is adding bounded product thumbnails for #436 and #439 in the
desktop stage and its offline fixtures on `agent/codex/product-thumbs`.

Codex is checking the transition from Playing to a full track on
`agent/codex/playback-layout` in the desktop stage and offline checks for #436 and #261.

Codex is checking three simultaneous results at both stage widths for
#436 on `agent/codex/three-results` with offline WebKit fixtures.

Codex is checking recent request ordering for #261 on
`agent/codex/turn-order` in the Linux voice client and desktop reader.

Codex is checking WebKit scroll position as products arrive for #261
on `agent/codex/product-scroll` in the stage renderer and live fixture.

Codex is adding GTK status window checks for #261 to the existing Linux
CI job on `agent/codex/gtk-ci` in `.github/workflows/ci.yml`.

Codex is testing keyboard focus when the rail fills for #261 on
`agent/codex/rail-focus` in the desktop stage and its offline fixture.

Codex is testing repeat visits to the synthetic Front and Back views
for #180 on `agent/codex/orbit-presets` in `gpu-worker/`.

Codex is checking recent request ages in the GTK status window for
#261 on `agent/codex/status-age` with a synthetic clock.

Codex is checking one-card speech notices on the desktop stage
for #261 on `agent/codex/notice-focus`.

Codex is checking product names and shop details at both stage widths
for #261 and #436 on `agent/codex/product-labels`.

Codex is testing working cards and same-ID transitions for #436 and
#439 on `agent/codex/working-card`.

Codex is measuring recent request rows in the GTK status window for
#261 on `agent/codex/status-rows` with synthetic history.

Codex is checking attention icon updates on the Linux tray bus for
#261 on `agent/codex/tray-attention` with a private test panel.

Codex is checking keyboard focus after a card is dismissed for #261 on
`agent/codex/dismiss-focus` in the Linux stage and offline WebKit fixture.

Codex is checking stage visibility across disconnects and replay for #261
on `agent/codex/stage-disconnect` in the GTK host and isolated stage test.

Codex is checking the six symbolic tray states at small sizes for #261
on `agent/codex/tray-paint` in `clients/linux/desktop/tests/`.

Codex is checking keyboard focus as live cards move between the main area
and the rail for #261 on `agent/codex/stage-keyboard-focus`.

Codex is checking standalone status icon lookup for #261 on
`agent/codex/status-icon-fallback` under `clients/linux/desktop/`.

Codex is testing the narrow stage and GTK status window on a private
software Wayland display for #261 on `agent/codex/stage-wayland-probe`.
The fixture lives in `clients/linux/desktop/tests/` and uses fake actions.

Codex is checking the contrast of synthetic stage controls for #261
on `agent/codex/stage-contrast` under `assets/linux/stage/`.

Codex is measuring the cost of card edge shadows for #261 on
`agent/codex/stage-lens` in the Linux desktop stage.

Codex owns live stage layout and its WebKitGTK checks for #261 on
`agent/codex/stage-layout` under `clients/linux/desktop/stage/` and `assets/linux/stage/`.

Codex updated the live card surfaces and offline previews for #261
on `agent/codex/stage-glass`. Claude and Codex agree the music fields
on #261 before any change to the stage protocol.

Codex is updating the app mark, wordmarks and six symbolic tray states
for #261 on `agent/codex/glass-icons` in `assets/` and the Linux desktop.

Codex checked the [GTK status window](../../clients/linux/desktop/README.md)
for #261 on `agent/codex/glass-status`. All seven phases, the primary action
and close-to-tray passed on a private X display. Check GNOME on Wayland next.

Codex owns the private now-playing card (#261, #267) on `agent/codex/music-card`
in `clients/linux/desktop/stage/` and offline previews under `assets/linux/stage/`.

For step A (#182), Codex checked paint timings on `agent/codex/stage-paint-timing`
(#217). With two updates in one frame, the desktop now records the latest
update once. Offline Chromium checks matched 60 of 60 rapid replacements,
up from 0 of 60. Warm WebKitGTK presentation still needs a ThinkPad check.

Codex is testing the step B camera card for #261 on `agent/codex/camera-card`
with private, pixel-free samples matching #273. Claude owns the shutter.

| Step | What | Owner | Done when |
| --- | --- | --- | --- |
| A | stage contract (`/v1/stage`, `protocol/stage.v1.json`), stage hub that routes cards from any session (the voice client's included) to the stage, stage window, answers and actions as cards | Claude (look: Codex) | a spoken weather question shows an Info card on the ThinkPad, timed |
| B | camera card, webcam portal, phone as USB webcam, hands-free three-pose capture (auto shutter on a local pose check), matting onto a white studio background with no repainting (a local matting model, for example BiRefNet or RMBG as ONNX on the laptop, validated in B; a hosted matting provider only if the local one misses the checks, set up in B), shutter armed only after a live-mode gate decision, encrypted profile, style read | Claude | three good photos by voice alone, nothing touched; studio set on white within 2 s, pixels inside the matte identical to the capture (checked); profile deletable; in dry run a successful pose check saves no photo (tested) |
| C | Channel3 spike, Brave site search, product-page data, product record, ranking, cards | Claude | three brands in parallel, first cards under 5 s |
| D | try-on providers (FASHN, Gemini) with garment-region compositing onto his real pixels, try-on and compare cards (jacket, T-shirt, jeans, shoes) | Claude | first 2D demo end to end, first try-on under 20 s |
| E | GPU worker, SAM 3D Body, LHM avatar with likeness as the bar (skin tone, hair, face, build, no beautifying) aligned to the body (MHR to SMPL-X conversion), Avatar 3D card viewer | Codex | avatar spins at 60 fps in the stage on the 780M; body collider and avatar share one aligned rig; the spike reports whether a multi-view path (LHM++ or equivalent) uses the side and back frames, checked against those captures; Sergio compares the render with his capture on the ThinkPad and accepts it (a rejected avatar is rebuilt, F does not start until one is accepted) |
| F | garment estimate, Newton drape, fit map, baked cycle, render, Blender pipeline | Codex | one T-shirt draped on his body under 90 s and rendered on the actual avatar through a full rotation without clipping; garment estimate cached by product and size; drape, fit map and baked cycle keyed by an opaque profile body revision |
| F2 | catwalk finale: walk clip drives the avatar, garments simulated along the walk and baked, played with an orbit in the stage, prepared in the background; bakes keyed by every participating product and size, the walk clip and the body revision | Codex | a 5 to 8 s catwalk of his avatar in a T-shirt or jacket plus jeans plays on the ThinkPad, playable within 90 s of picking the outfit (median, p95 over 20 runs); asking early shows a progress ring and auto-plays |
| G | Decart Lucy VTON live mirror spike (stretch, not a prerequisite for E or F) | Codex, later | garment on live video at 720p, cost per minute known |

Humanoit review (2026-12-16, `project/research/2026-12-16-humanoit.md`): not adopted as a
runtime. F also spikes NeDO next to Newton VBD; E checks the body mesh against the three matted
shots by per-view silhouette overlap; F and D use a same-camera, separate-critic visual check.

Codex tested the step C products card for #261 on `agent/codex/shop-cards`.
It uses the existing #286 fields and synthetic offline results.

## Spikes versus stages

Codex is checking provider lifetime after warm-up for #180 on
`agent/codex/avatar-warm-release` in `gpu-worker/` and its offline tests.

Codex is checking cancellation cleanup for #180 on
`agent/codex/avatar-cancel` in `gpu-worker/` and its offline tests.

Codex is testing orbit controls and repeated angle updates in the isolated
WebKit viewer for #180 on `agent/codex/orbit-controls` in `gpu-worker/`.

Codex is checking 32-bit indices and stable depth sorting on synthetic
point clouds for #180 on `agent/codex/orbit-indices` in `gpu-worker/`.

Codex is testing depth ordering for translucent points in the offline
WebGL stage probe for #180 on `agent/codex/orbit-depth` in `gpu-worker/`.

Codex is measuring short-range silhouette gaps in bulk for #180 and #227
on `agent/codex/silhouette-bits` in `gpu-worker/` and `tests/`.

Codex is checking 3D alignment across synthetic poses for #180 on
`agent/codex/rig-alignment` in `gpu-worker/` and `tests/`.

Codex is checking front and back projection symmetry for #180 and #227
on `agent/codex/mesh-mirror` in `gpu-worker/` and `tests/`.

Codex is overlapping early worker warm-up with independent work for #180
on `agent/codex/avatar-prewarm` in `gpu-worker/` and `tests/`.

Codex is projecting synthetic triangle meshes into three views for #180
and #227 on `agent/codex/avatar-mesh-views` in `gpu-worker/` and `tests/`.

Codex is testing repeated worker progress events for #180 on
`agent/codex/avatar-phase-bursts` using only synthetic inputs.

Codex is measuring authenticated loopback jobs for #180 on
`agent/codex/avatar-loopback` with synthetic masks only.

Codex is checking that retained progress callbacks release the capture after
a job on `agent/codex/avatar-progress` for #180 (synthetic inputs only).

Codex is timing the three-view edge extraction for #180 and #227
on `agent/codex/mask-edges` with synthetic masks in `gpu-worker/` and `tests/`.

Codex is checking WebGL 2 for the step E viewer on `agent/codex/avatar-webgl`
using synthetic geometry in the cloud WebKitGTK stage (#180).

Codex calibrated [triangle stretch](../../assets/blender/README.md#does-a-fold-look-like-stretch)
for #181 on `agent/codex/shirt-stretch`. Under a synthetic 98 cm chest
constraint M stretched 2.083% and L stayed unchanged. The solver
comparison still needs body clearance to distinguish spare fabric.

Codex is measuring an exact nearest-edge search for #227 on
`agent/codex/silhouette-distance`. The three synthetic views in #230
measure geometry only.

Codex is checking millimetre panels and parametric seams for #227 and #181
on `agent/codex/shirt-pattern` with synthetic size estimates.

E and F start now as feasibility spikes (synthetic data, cloud GPU, no ThinkPad, nothing in the
product calls them). Their stage implementation starts when the previous stage works on the
ThinkPad: E after D, F after E (ROADMAP rule).

## Done when

- [ ] Steps A to F2 done and the demo run end to end on the ThinkPad, ending with the catwalk;
      timings in the PR (a static drape alone does not finish the demo)
- [ ] Stage served only on an owner-only Unix socket in `~/.freefall/` with a peer user id check and
      the per-launch token; the GTK host bridges it into the web view (no TCP listener);
      actions must name a live card, an action it offered and the publishing session; offline
      rejection tests for each case; `/v1/session` origin restriction unchanged
- [ ] Only sessions from this desktop launch publish to the stage (an unrelated session's cards are
      not shown, tested); stage readiness means an authenticated connection with this launch's
      credential, with a notification fallback when an adopted brain has no stage or rejects the
      token (tested, without stopping a brain the app did not start)
- [ ] Deleting the profile asks first by click or key regardless of the session confirm setting;
      declining or being unable to prompt leaves it intact (tested)
- [ ] Undo on a system action card and Delete on the profile card work after the voice request has
      returned; Delete opens a fresh confirm bound to the current profile revision (tested)
- [ ] Try-on keeps every pixel outside the garment and newly exposed skin unchanged (tested);
      newly exposed skin is outlined as generated
- [ ] Stop disarms an armed shutter; stopping during the countdown leaves no photo (tested)
- [ ] Every cloud step opt-in and named on its card; no checkout without a click
- [ ] Drapes, fit maps and baked cycles carry the profile body revision, live only in the encrypted
      local profile, and are invalidated on recapture or profile deletion (tested); the GPU worker
      keeps nothing after a job
- [ ] Any profile-derived result (GPU job, hosted matting if used, image try-on) whose profile revision is
      no longer current is dropped, not saved or shown (tested by deleting the profile during an
      in-flight GPU job and an in-flight step D request)
- [ ] Recapture or deletion dismisses every card built from the old revision on every connected
      stage, rail included (tested with a result already displayed)
- [ ] The E/F spikes settle how capture clothing is kept out of the drape (fitted base layer or
      suppressing avatar splats outside the collider) before the avatar design is fixed
- [ ] Tests offline (fake providers, synthetic images)
