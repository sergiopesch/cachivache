// GNOME Shell --automation-script, only in a disposable headless session.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {sleep} from 'resource:///org/gnome/shell/ui/scripting.js';
import {createReuseGuard} from '../shell/withdrawal.mjs';
import {planReuse} from '../shell/snapshot.mjs';
import {matchesResultsWindow} from '../shell/target.mjs';

function check(ok, reason) {
    if (!ok)
        throw new Error(reason);
}

async function waitFor(condition, reason) {
    for (let i = 0; i < 100; i++) {
        if (condition())
            return;
        await sleep(25);
    }
    throw new Error(reason);
}

async function busQuery(method, name, connection = Gio.DBus.session) {
    const result = await connection.call('org.freedesktop.DBus',
        '/org/freedesktop/DBus', 'org.freedesktop.DBus', method,
        new GLib.Variant('(s)', [name]), null, Gio.DBusCallFlags.NONE, 1000, null);
    return result.deepUnpack()[0];
}

export async function run() {
    check(GLib.getenv('WAYLAND_DISPLAY') === 'cv-target-test' &&
        GLib.getenv('GSETTINGS_BACKEND') === 'memory', 'private session required');
    Main.overview.hide();
    await waitFor(() => !Main.overview.visible && !Main.overview.visibleTarget, 'overview still active');
    const lookupPid = (connection, name) => busQuery('GetConnectionUnixProcessID', name, connection);
    if (GLib.getenv('CACHIVACHE_TEST_SURFACE') === 'app-launch') {
        const {checkAppLaunch} = await import('./wayland_surface.mjs');
        await checkAppLaunch(lookupPid, check, waitFor);
        print('Desktop launch check passed. Forwarding and restart stayed quiet.');
        return;
    }
    const fixture = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('wayland_target.py');
    const child = Gio.Subprocess.new(['/usr/bin/python3', fixture.get_path()],
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
    const send = command => child.get_stdin_pipe().write_all(new TextEncoder().encode(command + '\n'), null);
    const signals = [];
    try {
        const stream = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
        const [line] = await stream.read_line_async(GLib.PRIORITY_DEFAULT, null);
        const {sender, statusId} = JSON.parse(new TextDecoder().decode(line));
        const owner = await busQuery('GetNameOwner', 'io.github.sergiopesch.Cachivache');
        const pid = await lookupPid(Gio.DBus.session, sender);
        check(pid === Number(child.get_identifier()), 'unexpected fixture process');
        const peer = {sender, owner, pid, statusId};
        const matches = w => matchesResultsWindow(Meta, w, peer);
        const created = new Map(), focused = new Set();
        let mapped = 0, matched = 0;
        let alreadyMapped = false, firstFrame = 0, focusedByFirstFrame = false;
        signals.push([global.display, global.display.connect('window-created', (_, w) => {
            created.set(w, matches(w));
        })]);
        signals.push([global.window_manager, global.window_manager.connect('map', (_, actor) => {
            const w = actor.get_meta_window();
            if (w.get_pid() !== pid)
                return;
            mapped++;
            if (matches(w)) {
                matched++;
                alreadyMapped = actor.is_mapped();
                const id = actor.connect('first-frame', () => {
                    actor.disconnect(id);
                    firstFrame = GLib.get_monotonic_time();
                    focusedByFirstFrame = focused.has(w) || w.has_focus();
                });
            }
        })]);
        signals.push([global.display, global.display.connect('notify::focus-window', display => {
            focused.add(display.focus_window);
        })]);
        send('other');
        await waitFor(() => global.display.focus_window?.get_pid() === pid, 'no initial focus');
        const other = global.display.focus_window;
        check(other?.get_pid() === pid && !matches(other), 'wrong initial focus');
        // Observe the exported tray properties even without a panel host.
        // The synthetic configuration error exercises the attention icon.
        focused.clear();
        async function exchange(command, expected = command) {
            if (command !== null)
                send(command);
            const [reply] = await stream.read_line_async(GLib.PRIORITY_DEFAULT, null);
            const response = reply && new TextDecoder().decode(reply);
            if (command === 'result' || command === 'prepare') {
                const [verb, id, extra] = (response || '').split(' ');
                check(verb === command && /^[0-9a-f]{32}$/.test(id) && extra === undefined,
                    'missing GTK request ID');
                return id;
            }
            if (command === 'tray-timing' || command === 'tray-open') {
                const match = /^(tray-timing|tray-open) (\d+) (\d+) (\d+)$/.exec(response);
                check(match?.[1] === command, 'missing tray timestamps');
                const times = match.slice(2).map(Number);
                check(times[2] <= GLib.get_monotonic_time(), 'future tray timestamp');
                return times;
            }
            check(response === expected, 'unexpected GTK reply');
        }
        async function checkTray(command, expectedMaps) {
            const reply = await exchange(command);
            const suffix = ['clear', 'tray-reset', 'tray-open'].includes(command) ? 'error' : 'error-results';
            for (const prop of ['IconName', 'AttentionIconName']) {
                const result = await Gio.DBus.session.call(sender, '/StatusNotifierItem',
                    'org.freedesktop.DBus.Properties', 'Get',
                    new GLib.Variant('(ss)', ['org.kde.StatusNotifierItem', prop]),
                    null, Gio.DBusCallFlags.NONE, 1000, null);
                const icon = result.deepUnpack()[0].deepUnpack();
                check(icon === `io.github.sergiopesch.Cachivache-${suffix}-symbolic`, 'wrong tray icon');
            }
            await sleep(100);
            if (command === 'tray-open') {
                await waitFor(() => firstFrame, 'missing Results frame');
                check(mapped === expectedMaps && matched === 1, 'expected one Results map');
            } else {
                check(mapped === expectedMaps && !focused.size && global.display.focus_window === other,
                    'background tray update mapped a window or changed focus');
            }
            return reply;
        }
        const mode = GLib.getenv('CACHIVACHE_TEST_SURFACE');
        if (['tray-timing', 'tray-settled', 'tray-open'].includes(mode)) {
            check(GLib.getenv('CACHIVACHE_TEST_WEBKIT') === '1', 'tray timing requires WebKit');
            await timeTray(sender, checkTray, mode, () => firstFrame);
            return;
        }
        for (const command of ['waiting', 'waiting', 'clear'])
            await checkTray(command, 1);
        print('Tray check passed. No extra maps or focus changes.');
        if (mode === 'pending-cancel' || mode === 'visible-cancel' || mode === 'visible-frame') {
            const {checkInterrupt} = await import('./wayland_surface.mjs');
            await checkInterrupt(child, sender, lookupPid, send, mode, check, waitFor);
            check(mapped === 1 && !focused.size && global.display.focus_window === other,
                'interruption opened a window or changed focus');
            print('Cancellation check passed. Stop and mask retired the label before the next paint.');
            return;
        }
        if (mode === 'lifecycle') {
            const {checkLifecycle} = await import('./wayland_surface.mjs');
            let keyFocusChanged = false, settingsChanged = false;
            signals.push([global.stage, global.stage.connect('notify::key-focus', () => {
                keyFocusChanged = true;
            })]);
            for (const key of ['enabled-extensions', 'disabled-extensions']) {
                signals.push([global.settings, global.settings.connect('changed::' + key, () => {
                    settingsChanged = true;
                })]);
                // GSettings only signals a key read after connecting.
                global.settings.get_strv(key);
            }
            await checkLifecycle(child, sender, lookupPid, send, exchange, check, waitFor);
            check(!settingsChanged, 'extension lists changed');
            check(mapped === 1 && !focused.size && !keyFocusChanged && global.display.focus_window === other,
                'extension lifecycle opened a window or changed focus');
            print('Lifecycle check passed. Only fresh requests survived re-enable.');
            return;
        }
        if (mode === 'pending-owner' || mode === 'visible-owner') {
            const {checkOwner} = await import('./wayland_surface.mjs');
            await checkOwner(child, sender, lookupPid, send,
                mode === 'visible-owner', check, waitFor);
            check(mapped === 1, 'owner test opened a window');
            print('Owner check passed. Rejected foreign and replayed requests. Disable and app exit retired the label.');
            return;
        }
        if (mode === 'overview' || mode === 'lock') {
            const {checkCancellation} = await import('./wayland_surface.mjs');
            await checkCancellation(check, waitFor, mode, true);
            await checkCancellation(check, waitFor, mode);
            check(mapped === 1, 'privacy check opened a window');
            print('Privacy check passed. Both pending and visible labels stayed hidden on return.');
            return;
        }
        if (mode === 'workspace') {
            const {checkCancellation} = await import('./wayland_surface.mjs');
            await checkCancellation(check, waitFor, 'workspace');
            print('Workspace check passed. The label stayed hidden on return.');
            return;
        }
        if (mode === 'scale' || mode === 'mixed') {
            const {checkScale} = await import('./wayland_surface.mjs');
            await checkScale(other, check, waitFor, mode === 'mixed');
            check(mapped === 1 && !focused.size && global.display.focus_window === other,
                'scaled surface opened a window or changed focus');
            if (mode === 'mixed')
                print('Mixed check passed. The neighbouring window’s shadow retired the label.');
            else
                print('Scale check passed. One logical pixel of movement retired the label at 125%.');
            return;
        }
        if (mode === '1') {
            const {checkSurface} = await import('./wayland_surface.mjs');
            await checkSurface(other, check, waitFor, {child, sender, lookupPid, send});
            check(mapped === 1 && !focused.size && global.display.focus_window === other,
                'surface mapped a window or changed focus');
            print('Surface check passed. No new window or focus change. Overlap withdrew the surface.');
            return;
        }
        const cancelSwitch = GLib.getenv('CACHIVACHE_TEST_CANCEL_SWITCH') === '1';
        const cancelDelivery = GLib.getenv('CACHIVACHE_TEST_CANCEL_DELIVERY') === '1';
        const cancelObserved = GLib.getenv('CACHIVACHE_TEST_CANCEL_OBSERVED') === '1';
        const cancelOverlap = GLib.getenv('CACHIVACHE_TEST_CANCEL_OVERLAP') === '1';
        check([cancelSwitch, cancelDelivery, cancelObserved, cancelOverlap].filter(Boolean).length <= 1,
            'choose one cancellation point');
        check(!(cancelObserved || cancelOverlap) || GLib.getenv('CACHIVACHE_TEST_WEBKIT') === '1',
            'heading observations require WebKit');
        const first = await exchange('result');
        await waitFor(() => firstFrame, 'no matched first frame');
        await sleep(250);
        const windows = global.get_window_actors().map(a => a.get_meta_window()).filter(w => w.get_pid() === pid);
        check(windows.length === 2 && windows.includes(other), 'expected both fixture windows');
        const view = windows.find(w => w !== other);
        check(created.has(other) && created.has(view) && !created.get(other), 'missing or wrong creation');
        check(!matches(other) && matches(view), 'wrong shared window');
        check(!matchesResultsWindow(Meta, view, {...peer, owner: null}), 'accepted lost owner');
        check(mapped === 2 && matched === 1, 'expected exactly one matching map');
        print(`Target check passed. Matched at creation ${created.get(view)}, at map ${matched}/${mapped}, ` +
            `already mapped ${alreadyMapped}, focused by first frame ${focusedByFirstFrame}, took focus ${focused.has(view)}.`);

        // Prepare two synthetic, non-overlapping windows. Only the private
        // fixture moves its own windows, before measuring the page switch.
        await exchange('status');
        // Switching away revokes the first request even before the next
        // reuse. Its delayed withdrawal must not close the status page.
        await exchange(`retire ${first}`, 'stale');
        check(matches(view) && view.get_compositor_private().is_mapped(), 'lost status window');
        view.move_frame(false, 128, 120);
        other.move_frame(false, 800, 100);
        other.activate(global.get_current_time());
        await waitFor(() => global.display.focus_window === other, 'could not focus fixture');
        await sleep(350);
        focused.clear();
        if (GLib.getenv('CACHIVACHE_TEST_POPULATED') === '1') {
            check(GLib.getenv('CACHIVACHE_TEST_WEBKIT') === '1', 'populated page requires WebKit');
            await checkTray('populate', 2);
            print('Population check passed. One unread answer behind status. No extra maps or focus changes.');
        }
        const pending = await exchange('prepare');
        check(pending !== first, 'GTK recycled the request ID');
        const observe = context => ({stable: true, context, verifiedTarget: matches(view) ? view : null});
        const {x, y, width, height} = view.get_buffer_rect();
        const reuse = planReuse(global, Main, [{width, height}], observe(pending));
        const workspace = global.workspace_manager.get_active_workspace();
        const area = workspace.get_work_area_for_monitor(view.get_monitor());
        // The client shadow can cross an edge even when the buffer
        // would fit elsewhere. Reuse must leave this window in place.
        if (x < area.x || y < area.y ||
            x + width > area.x + area.width || y + height > area.y + area.height) {
            check(!reuse, 'accepted a buffer outside the work area');
            await exchange(`cancel ${pending}`);
            await exchange(`reuse ${pending}`, 'stale');
            print('Reuse refusal check passed. The decorated view extends outside the work area.');
            return;
        }
        check(reuse, 'no in-place plan for fixture');
        focused.clear();
        const current = await checkWithdrawal(view, other, exchange, observe,
            {first, pending, initial: reuse, cancelSwitch, cancelDelivery, cancelObserved, cancelOverlap});
        await retire(view, exchange, current);
        await exchange(`retire ${current}`, 'stale');
        await exchange(`deliver ${current}`, 'stale');
        await exchange(`confirm ${current}`, 'stale');
        await checkTray('background', 2);
        print('Retirement check passed. GTK unmapped, Shell removed the view and the tray update stayed quiet.');
        if (cancelSwitch)
            print('Cancellation check passed. Masked during the switch. Late delivery rejected.');
        else if (cancelDelivery)
            print('Delivery check passed. Masked before the reply. Late confirmation rejected.');
        else if (cancelObserved)
            print('Observation check passed. Held headings stayed unread after cancellation.');
        else if (cancelOverlap)
            print('Overlap check passed. The guard withdrew before confirmation. All answers stayed unread.');
        else
            print('Reuse check passed. Stable bounds, no extra maps or focus changes. Overlap cancelled reuse.');
    } finally {
        for (const [obj, id] of signals)
            obj.disconnect(id);
        child.get_stdin_pipe().close(null);
        await child.wait_check_async(null);
    }
}

// Time the first receipt of each icon notification on Shell's private
// bus. Property checks and the focus observation period finish later.
async function timeTray(sender, checkTray, mode, getFirstFrame) {
    const bus = Gio.DBus.session;
    const received = new Map();
    const id = bus.signal_subscribe(sender, 'org.kde.StatusNotifierItem', null,
        '/StatusNotifierItem', null, Gio.DBusSignalFlags.NONE,
        (_bus, _sender, _path, _iface, member) => {
            if ((member === 'NewIcon' || member === 'NewAttentionIcon') && !received.has(member))
                received.set(member, GLib.get_monotonic_time());
        });
    let pageReady;
    async function measure() {
        received.clear();
        const sent = GLib.get_monotonic_time();
        const [ready, start, shown] = await checkTray('tray-timing', 1);
        pageReady ??= ready;
        check(ready > 0 && ready === pageReady && ready <= start, 'missing or replaced tray page');
        const age = start - ready;
        check(mode !== 'tray-settled' || age >= 350000, 'tray control started too early');
        check(received.size === 2, 'missing tray icon notification');
        const times = [...received.values()];
        check(sent <= start && start <= shown && shown <= Math.min(...times),
            'out-of-order tray timestamps');
        const delivered = Math.max(...times);
        return `to_shown_us=${shown - start} from_shown_us=${delivered - shown} ` +
            `total_us=${delivered - start} page_age_us=${age}`;
    }
    try {
        // Read both unmarked properties after installing the signal match.
        await checkTray('clear', 1);
        const first = await measure();
        if (mode === 'tray-open') {
            received.clear();
            const sent = GLib.get_monotonic_time();
            const [ready, start, painted] = await checkTray('tray-open', 2);
            check(ready === pageReady && sent <= start && start <= painted,
                'wrong page or invalid opening timestamps');
            check(received.size === 2 && Math.min(...received.values()) >= start, 'missing tray reset on read');
            print(`Tray timing first ${first}`);
            const frame = getFirstFrame();
            check(frame >= start, 'Results frame preceded the request');
            print(`Tray open to_painted_us=${painted - start} to_first_frame_us=${frame - start}`);
            print('Tray open passed. The answer stayed quiet until requested and both icons reset on read.');
            return;
        }
        await checkTray('tray-reset', 1);
        const repeat = await measure();
        print(`Tray timing first ${first}`);
        print(`Tray timing repeat ${repeat}`);
        print('Tray timing passed. Both answers marked the tray without mapping a window or changing focus.');
    } finally {
        bus.signal_unsubscribe(id);
    }
}

// The private test owns both synthetic windows. Check paint order
// independently of the snapshot guard using the two buffer rectangles.
async function checkWithdrawal(view, other, exchange, observe, options) {
    const {first, pending, initial, cancelSwitch, cancelDelivery, cancelObserved, cancelOverlap} = options;
    const actor = view.get_compositor_private();
    let withdrawals = 0, visibleOverlap = false, clearAgain = false;
    let firstOverlapWidth = null;
    let frames = 0, withdrawn = null, exposed = false;
    const arm = createReuseGuard(global.stage, request => {
        withdrawn = request;
        withdrawals++;
        // Zero opacity alone leaves the actor in the pointer pick tree.
        actor.set_opacity(0);
        actor.hide();
    });
    const previous = arm(pending, initial, () => observe(pending));
    check(previous, 'could not guard the pending view');
    let paint, stop;
    try {
        paint = global.stage.connect('paint-view', () => {
            frames++;
            if (withdrawals && (actor.is_mapped() || actor.get_paint_opacity() !== 0))
                exposed = true;
            const a = view.get_buffer_rect(), b = other.get_buffer_rect();
            if (a.x < b.x + b.width && b.x < a.x + a.width &&
                a.y < b.y + b.height && b.y < a.y + a.height) {
                firstOverlapWidth ??= Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
                if (withdrawals !== 1 || actor.get_paint_opacity() !== 0)
                    visibleOverlap = true;
            } else if (firstOverlapWidth !== null) {
                clearAgain = true;
            }
        });
        // Supersede the pending request before GTK switches pages.
        const current = await exchange('prepare');
        check(current !== first && current !== pending && !withdrawals, 'invalid replacement');
        const {width, height} = view.get_buffer_rect();
        const reuse = planReuse(global, Main, [{width, height}], observe(current));
        check(reuse, 'no replacement plan');
        stop = arm(current, reuse, () => observe(current));
        check(stop && !withdrawals && !initial.revalidate(observe(pending)), 'guard transfer failed');
        await exchange(`reuse ${pending}`, 'stale');
        const r = view.get_frame_rect();
        function picksResult() {
            const picked = global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE,
                r.x + Math.floor(r.width / 2), r.y + Math.floor(r.height / 2));
            return Boolean(picked && (actor === picked || actor.contains(picked)));
        }
        await exchange(`deliver ${current}`, 'stale');
        check(!withdrawals && picksResult(), 'status page was not selectable before reuse');
        async function cancelAndCheck(verb, reply) {
            stop();
            check(withdrawn === current && !actor.is_mapped() && !picksResult(),
                `${verb} was not masked synchronously`);
            if (reply)
                await reply;
            const before = frames;
            global.stage.queue_redraw();
            await waitFor(() => frames > before, 'no paint after cancellation');
            check(withdrawals === 1 && !reuse.revalidate(observe(current)), 'cancelled request still valid');
            check(!exposed && !picksResult() && !actor.is_mapped(), 'cancelled placement exposed the view');
        }
        // exchange writes synchronously. Cancel before consuming the reply.
        function sendAndCheck(verb, cancel) {
            const reply = exchange(`${verb} ${current}`);
            return cancel ? cancelAndCheck(verb, reply) : reply;
        }
        await sendAndCheck('reuse', cancelSwitch);
        if (cancelSwitch)
            return withdrawn;
        await exchange(`confirm ${current}`, 'stale');
        check(!withdrawals && reuse.revalidate(observe(current)), 'unexpected refusal after switch');
        await sendAndCheck('deliver', cancelDelivery);
        if (cancelDelivery)
            return withdrawn;
        if (cancelObserved || cancelOverlap) {
            await exchange(null, `observed ${current}`);
            check(!withdrawals && picksResult() && reuse.revalidate(observe(current)),
                'placement lost before heading observations');
            if (cancelObserved) {
                await cancelAndCheck('observation');
                return withdrawn;
            }
        }
        await exchange(`deliver ${current}`, 'stale');
        await exchange(`confirm ${pending}`, 'stale');
        previous();  // a delayed Stop for the old guard cannot mask the new result
        await exchange(`reuse ${current}`, 'stale');
        await exchange('retire', 'stale');
        await exchange(`retire ${current} extra`, 'stale');
        await exchange(`retire ${pending}`, 'stale');
        await exchange(`retire ${first}`, 'stale');
        const deliveredAt = frames;
        global.stage.queue_redraw();
        await waitFor(() => frames > deliveredAt, 'no paint after delivery');
        check(!withdrawals && firstOverlapWidth === null && reuse.revalidate(observe(current)),
            'bounds changed during reuse');
        // In the overlap case only the geometry change may withdraw
        // the guard. Keep GTK's heading observations unconfirmed.
        if (!cancelOverlap) {
            await exchange(`confirm ${current}`);
            await exchange(`confirm ${current}`, 'stale');
        }
        // Same point before and after withdrawal. Never inject input.
        check(picksResult(), 'expected the visible result at its centre');
        if (cancelOverlap) {
            // Cross the buffer edge by one logical pixel. Keep the
            // centre clear so the blocker cannot intercept our pick.
            const a = view.get_buffer_rect();
            const inset = other.get_frame_rect().x - other.get_buffer_rect().x;
            other.move_frame(false, a.x + a.width - 1 + inset, 180);
        } else {
            other.move_frame(false, 180, 180);
        }
        await waitFor(() => firstOverlapWidth !== null, 'no overlapping paint');
        check(!visibleOverlap && !exposed && withdrawals === 1, 'too late to mask the result');
        if (cancelOverlap)
            check(firstOverlapWidth === 1 && !picksResult(),
                'expected a one-pixel overlap with the result excluded from picking');
        other.move_frame(false, 800, 100);
        await waitFor(() => clearAgain, 'no clear paint after overlap');
        check(!visibleOverlap && !exposed && withdrawals === 1 && !reuse.revalidate(observe(current)) &&
            actor.get_paint_opacity() === 0,
            'reuse revived after overlap');
        check(!picksResult() && !actor.is_mapped(), 'hidden result still intercepts pointer picks');
        print('Withdrawal check passed. Masked before overlap and removed from pointer picking.');
        check(withdrawn === current, 'masked the wrong request');
        print('Request check passed. Status and reuse survived stale withdrawal. Duplicate ignored.');
        print('Guard check passed. Only the replacement withdrew on overlap.');
        return withdrawn;
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        stop?.();
        previous();
    }
}

// Follow the masked actor until Mutter releases it. An acknowledgement
// from GTK alone cannot rule out a closing animation or a surviving actor.
async function retire(view, exchange, request) {
    const actor = view.get_compositor_private();
    let remapped = false, unmanaged = false, destroyed = false;
    const mapping = actor.connect('notify::mapped', () => {
        if (actor.is_mapped())
            remapped = true;
    });
    const destroy = actor.connect('destroy', () => { destroyed = true; });
    const unmanage = view.connect('unmanaged', () => { unmanaged = true; });
    try {
        await exchange(`retire ${request}`);
        await waitFor(() => unmanaged && destroyed, 'Shell retained the withdrawn window');
        check(!remapped && !global.get_window_actors().includes(actor),
            'withdrawn actor reappeared during teardown');
    } finally {
        if (!destroyed) {
            actor.disconnect(mapping);
            actor.disconnect(destroy);
        }
        if (!unmanaged)
            view.disconnect(unmanage);
    }
}
