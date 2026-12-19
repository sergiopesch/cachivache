// Private Shell session only. Never accept app content or publish a bus API.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {planShellSurface} from '../shell/snapshot.mjs';
import {createSurfaceSession} from '../shell/owner.mjs';
import {clock} from '../shell/clock.mjs';
import {APP_ID} from '../shell/target.mjs';
import {prepareSurface} from '../shell/surface.mjs';

// Mutter 48 needs the axes. Mutter 50 always maximizes both and
// warns on extra arguments, even though it still exports MaximizeFlags.
const maximizeArgs = Meta.Window.prototype.maximize.length ? [Meta.MaximizeFlags.BOTH] : [];

const size = {width: 320, height: 88};
const weather = 'Weather   14 °C';
const updatedWeather = 'Weather   18 °C';

function makeLabel(text = weather) {
    return new St.Label({
        text, reactive: false, can_focus: false,
        opacity: 0, clip_to_allocation: true,
        style: 'background-color: #183345; color: white; border-radius: 18px; padding: 20px; font-size: 22px;',
    });
}

function liveResult(sequence, lifetimeUs = 10000000) {
    return {stable: true, context: {}, sequence, expiresAtUs: clock.nowUs() + lifetimeUs};
}

function allocate(label, check, {session, message, result, main = Main, monitor} = {}) {
    const context = {};
    const observe = () => result ?? {stable: true, context, monitor};
    const handle = session ? session.prepare(message, [size], observe, label)
        : prepareSurface(global, main, [size], observe, label);
    check(handle, 'no room for the test surface');
    if (session) {
        check(handle.allocate(), 'could not allocate a transparent label');
        return handle;
    }
    // Keep the standalone probes for cancellation before Clutter allocates.
    const {x, y, width, height} = handle.rect;
    label.set_position(x, y);
    label.set_size(width, height);
    Main.uiGroup.add_child(label);
    return handle;
}

export async function checkCancellation(check, waitFor, when, pending = when === 'pending') {
    // Exercise the real mode signals on a separate instance. Never lock
    // the active session or touch the system screen shield.
    let main = Main;
    if (when === 'lock') {
        const {SessionMode} = await import('resource:///org/gnome/shell/ui/sessionMode.js');
        main = {sessionMode: new SessionMode(), overview: Main.overview, layoutManager: Main.layoutManager};
    }
    const label = makeLabel();
    let handle, paint, visible = false, cancelled = false, checked = false, exposed = false;
    try {
        handle = allocate(label, check, {main});
        paint = global.stage.connect('paint-view', () => {
            if (cancelled) {
                checked = true;
                if (label.is_mapped() || label.get_opacity() !== 0)
                    exposed = true;
            } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                visible = true;
            }
        });
        if (!pending) {
            await waitFor(() => label.has_allocation(), 'missing transparent allocation');
            check(handle.reveal(), 'initial reveal failed');
        }
        if (!pending && when !== 'before paint')
            await waitFor(() => visible, 'label never visible');
        if (when === 'overview') {
            Main.overview.show();
            check(Main.overview.visibleTarget && !label.visible, 'overview missed the label');
        } else if (when === 'lock') {
            main.sessionMode.pushMode('unlock-dialog');
            check(main.sessionMode.isLocked && !label.visible, 'lock missed the label');
            main.sessionMode.popMode('unlock-dialog');
            check(!main.sessionMode.isLocked, 'fixture did not unlock');
        } else if (when === 'workspace') {
            const manager = global.workspace_manager;
            const start = manager.get_active_workspace();
            const other = manager.get_workspace_by_index(1);
            check(other && other !== start, 'second fixture workspace missing');
            other.activate(global.get_current_time());
            check(manager.get_active_workspace() === other && !label.is_mapped(),
                'workspace switch did not immediately hide the label');
            start.activate(global.get_current_time());
            check(manager.get_active_workspace() === start, 'workspace did not return');
        } else {
            check(!visible, 'paint before Stop');
            handle.cancel();
        }
        cancelled = true;
        // A premature reveal can fail on its own while allocation is
        // pending. Check that cancellation itself did the hiding first.
        check(!label.visible && !label.is_mapped() && label.get_opacity() === 0,
            'label not hidden after ' + when);
        if (when === 'overview') {
            await waitFor(() => checked, 'no overview paint');
            Main.overview.hide();
            await waitFor(() => !Main.overview.visible, 'overview did not close');
            checked = false;
        }
        global.stage.queue_redraw();
        await waitFor(() => checked, 'no paint after cancellation');
        check(!exposed && !handle.reveal(), 'label returned after ' + when);
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        handle?.cancel();
        label.destroy();
    }
}

export async function checkScale(other, check, waitFor, mixed) {
    const monitor = Main.layoutManager.primaryIndex;
    const target = global.display.get_monitor_geometry(monitor);
    const scale = global.display.get_monitor_scale(monitor);
    check(scale === 1.25 && target.x === 0 && target.y === 0 &&
        target.width === 1536 && target.height === 960 &&
        global.display.get_n_monitors() === (mixed ? 2 : 1),
        'expected a 1920 × 1200 primary monitor at 125% and the requested monitor count');

    // In either layout the shadow starts a quarter of a physical pixel past a boundary.
    // In the mixed case only the shadow should reach the primary monitor.
    // Keep the frame on the neighbour even with GTK's narrower
    // 25-pixel shadow. The buffer still crosses the monitor boundary.
    const left = mixed ? target.width - 15 : 1201;
    const actor = other.get_compositor_private();
    const frameX = left + other.get_frame_rect().x - other.get_buffer_rect().x;
    other.move_frame(false, frameX, 52);
    await waitFor(() => other.get_buffer_rect().x === left &&
        actor.get_transformed_position()[0] === left, 'shadow did not reach the test edge');

    const label = makeLabel();
    let handle, paint, visible = false, near = false, returned = false, exposed = false;
    try {
        if (mixed) {
            const neighbour = other.get_monitor();
            const area = global.display.get_monitor_geometry(neighbour);
            check(neighbour !== monitor && global.display.get_monitor_scale(neighbour) === 1 &&
                area.x === target.width && other.get_frame_rect().x > area.x,
                'expected the frame on the 100% neighbour');

            // An unspecified monitor follows focus. Compare that plan
            // with the explicit request below without revealing twice.
            const plan = planShellSurface(global, Main, [size], {stable: true, context: {}}, label);
            check(plan, 'no placement on the focused monitor');
            plan.cancel();
            check(plan.rect.x >= area.x && plan.rect.x + size.width <= area.x + area.width &&
                plan.rect.y >= area.y && plan.rect.y + size.height <= area.y + area.height,
                'placement did not follow focus');
        }
        handle = allocate(label, check, {monitor: mixed ? monitor : undefined});
        await waitFor(() => label.has_allocation(), 'missing scaled allocation');
        paint = global.stage.connect('paint-view', (stage, view) => {
            if (view.get_scale() !== scale)
                return;
            const b = other.get_buffer_rect();
            const [actorX] = actor.get_transformed_position();
            // Check the first encroachment, even if only one has moved.
            // Restore the gap only after both reach the closer position.
            if (near || b.x < left || actorX < left) {
                if (label.is_mapped() || label.get_opacity() !== 0)
                    exposed = true;
                if (b.x === left - 1 && actorX === left - 1)
                    near = true;
                if (near && b.x === left && actorX === left)
                    returned = true;
            } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                const [x, y] = label.get_transformed_position();
                const [width, height] = label.get_transformed_size();
                const right = x + width;
                const gap = Math.floor(b.x * scale) - Math.ceil(right * scale);
                visible = y < b.y + b.height && b.y < y + height &&
                    b.x === left && b.x - right === 8 && gap === 9;
            }
        });
        check(handle.reveal(), 'scaled reveal failed');
        await waitFor(() => visible, 'expected eight logical pixels and nine whole physical pixels');
        other.move_frame(false, frameX - 1, 52);
        await waitFor(() => near, 'no paint with a seven-pixel gap');
        check(!exposed, 'label survived a one-pixel move into the gap');
        other.move_frame(false, frameX, 52);
        await waitFor(() => returned, 'no paint after restoring the gap');
        check(!exposed && !handle.reveal(), 'label returned with the gap');
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        handle?.cancel();
        label.destroy();
    }
}

// Stop can run inside layout. Keep the actor detached through the
// following frame, when Clutter processes any remaining layout work.
async function checkLayoutStop(check, waitFor) {
    const label = makeLabel();
    const context = {};
    const handle = prepareSurface(global, Main, [size], () => ({stable: true, context}), label);
    let paint, stopped = false, painted = false;
    const signal = label.connect('notify::allocation', () => {
        if (!stopped) {
            stopped = true;
            handle.cancel();
        }
    });
    try {
        check(handle && !handle.allocate() && stopped, 'missed Stop during allocation');
        const retired = () => !label.get_parent() && !label.is_mapped() &&
            label.get_opacity() === 0 && label.text === '';
        check(retired(), 'layout Stop left a label attached');
        paint = global.stage.connect('paint-view', () => { painted = true; });
        global.stage.queue_redraw();
        await waitFor(() => painted, 'missing paint after layout Stop');
        check(retired() && !handle.reveal(), 'layout Stop allowed a later reveal');
        print('Layout Stop check passed. The label stayed detached.');
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        label.disconnect(signal);
        handle?.cancel();
        label.destroy();
    }
}

export async function checkSurface(other, check, waitFor, fixture) {
    const label = makeLabel();
    let handle, paint, focusChanged = false;
    const focus = global.stage.connect('notify::key-focus', () => { focusChanged = true; });
    let withdrawals = 0, visible = false, overlap = false, exposed = false, clear = false;
    try {
        await checkLayoutStop(check, waitFor);
        await checkCancellation(check, waitFor, 'pending');
        await checkCancellation(check, waitFor, 'before paint');
        print('Stop check passed. No reveal while pending or on the first paint.');
        handle = allocate(label, check);
        const {x, y, width, height} = handle.rect;
        await waitFor(() => label.has_allocation(), 'no allocation while transparent');
        label.connect('hide', () => { withdrawals++; });
        paint = global.stage.connect('paint-view', () => {
            const b = other.get_buffer_rect();
            const intersects = x < b.x + b.width && b.x < x + width &&
                y < b.y + b.height && b.y < y + height;
            if (intersects)
                overlap = true;
            else if (overlap)
                clear = true;
            if (overlap && (label.is_mapped() || label.get_paint_opacity() !== 0))
                exposed = true;
            if (!overlap && label.is_mapped() && label.get_paint_opacity() === 255)
                visible = true;
        });
        check(handle.reveal(), 'surface did not fit before reveal');
        await waitFor(() => visible, 'surface never appeared');
        const picked = global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE,
            x + width / 2, y + height / 2);
        check(!withdrawals && picked !== label && !(picked && label.contains(picked)),
            'surface intercepted the pointer or withdrew too soon');
        // Only the fixture moves its own synthetic blocker.
        other.move_frame(false, x, y);
        await waitFor(() => overlap, 'no overlapping paint');
        check(withdrawals === 1 && !exposed, 'surface visible on overlap');
        other.move_frame(false, 120, 180);
        await waitFor(() => clear, 'no clear paint after overlap');
        check(!exposed && withdrawals === 1 && !handle.reveal(),
            'surface revived after withdrawal');

        // Even a fresh request must be refused on a full desktop.
        const workspace = global.workspace_manager.get_active_workspace();
        const area = workspace.get_work_area_for_monitor(other.get_monitor());
        other.maximize(...maximizeArgs);
        await waitFor(() => {
            const frame = other.get_frame_rect();
            return frame.x === area.x && frame.y === area.y &&
                frame.width === area.width && frame.height === area.height;
        }, 'fixture did not fill the work area');
        check(!planShellSurface(global, Main, [size], {stable: true, context: {}}, label),
            'accepted a surface over a maximized window');
        print('Refusal check passed. Maximized blocker left no room.');
        await checkRestoredSpace(other, fixture, check, waitFor);
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        handle?.cancel();
        label.destroy();
        global.stage.disconnect(focus);
    }
    check(!focusChanged, 'Shell key focus changed');
}

// Only the synthetic blocker changes size. A retry arrives while the
// original result is still live and the same label now has room.
async function checkRestoredSpace(other, {child, sender, lookupPid, send}, check, waitFor) {
    const session = createSurfaceSession(global, Main, await appProxy(), sender,
        child, lookupPid, clock, newRevealPath);
    check(session && await session.ready, 'could not verify the fixture for placement');
    const label = makeLabel();
    let paint;
    try {
        const result = liveResult(1);
        let reads = 0;
        const observe = () => { reads++; return result; };
        const first = await revealMessage(send, session.revealPath, 1);
        check(!session.prepare(first, [size], observe, label) && reads === 1,
            'expected a placement refusal on the full desktop');

        other.unmaximize(...maximizeArgs);
        await waitFor(() => {
            const plan = planShellSurface(global, Main, [size], result, label);
            plan?.cancel();
            return plan;
        }, 'restoring the blocker did not free space');
        const retry = await revealMessage(send, session.revealPath, 1);
        check(retry.sender === sender && retry.path === first.path && retry.sequence === first.sequence,
            'expected the same request on the same binding');
        check(clock.nowUs() < result.expiresAtUs, 'result expired before the retry');
        check(!session.prepare(retry, [size], observe, label) && reads === 1,
            'restoring the blocker revived a refused request');

        // Include the private bus round trip and placement in the sample.
        const start = clock.nowUs();
        const message = await revealMessage(send, session.revealPath, 2);
        const handle = allocate(label, check, {session, message, result: liveResult(2)});
        check(label.has_allocation() && label.get_opacity() === 0 && label.text === '',
            'expected an empty transparent allocation after restore');
        const painted = await waitForEvent(resolve => {
            paint = global.stage.connect('paint-view', () => {
                // A later paint must not conceal a missed first frame.
                const visible = label.is_mapped() && label.get_paint_opacity() === 255;
                resolve(visible ? clock.nowUs() : null);
            });
            check(handle.reveal(), 'a fresh request could not use the restored space');
        }, 'no paint after restore');
        check(painted !== null, 'label missed the first paint after restore');
        print(`Fresh reveal to paint (us) ${painted - start}`);
        print('Restore check passed. Only the new request could use the free space.');
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        session.disable();
        label.destroy();
    }
}

// No exported method. The test bus delivers unicast signals from two
// different connections. Only the app is allowed to issue requests.
function newRevealPath() {
    return '/test/reveal/r' + GLib.uuid_string_random().replaceAll('-', '');
}

// Bound a missing signal just like waitFor, without sampling the event
// on its polling interval. The caller owns the signal subscription.
async function waitForEvent(start, reason) {
    const timeout = GLib.timeout_source_new(2500);
    try {
        return await new Promise((resolve, reject) => {
            timeout.set_callback(() => {
                reject(new Error(reason));
                return GLib.SOURCE_REMOVE;
            });
            timeout.attach(null);
            start(resolve);
        });
    } finally {
        timeout.destroy();
    }
}

async function revealMessage(send, destinationPath, sequence) {
    const bus = Gio.DBus.session;
    const destination = bus.get_unique_name();
    const iface = 'org.example.CachivacheTest';
    let id;
    try {
        return await waitForEvent(resolve => {
            id = bus.signal_subscribe(null, iface, 'Reveal', null, null,
                Gio.DBusSignalFlags.NO_MATCH_RULE, (connection, sender, path, _iface, _name, args) => {
                    resolve({connection, sender, path, sequence: args.deepUnpack()[0]});
                });
            if (send)
                send(`reveal ${destination} ${sequence} ${destinationPath}`);
            else
                bus.emit_signal(destination, destinationPath, iface, 'Reveal', new GLib.Variant('(u)', [sequence]));
        }, 'missing reveal signal');
    } finally {
        if (id)
            bus.signal_unsubscribe(id);
    }
}

// Keep the original ATK references. A hidden actor can still have a
// readable name, and its ClutterText child can still expose the text.
function watchLabel(label, text = weather) {
    const accessible = label.get_accessible();
    const child = label.clutter_text.get_accessible();
    function empty() {
        return label.text === '' && !accessible.accessible_name &&
            !child.accessible_name && child.get_character_count() === 0 && !child.get_text(0, -1);
    }
    return {
        pending: () => empty() && accessible.get_index_in_parent() >= 0,
        shown: () => accessible.accessible_name === text && child.get_text(0, -1) === text,
        retired: () => empty() && !label.get_parent() && !accessible.get_parent() &&
            accessible.get_index_in_parent() === -1,
    };
}

// Receive both interruptions synchronously on the verified app's bus.
// Only the opt-in headless test reads synthetic pixels. No capture acknowledgement.
export async function checkInterrupt(child, sender, lookupPid, send, mode, check, waitFor) {
    const visible = mode !== 'pending-cancel';
    const probe = mode === 'visible-frame' ? await import('./wayland_frame.mjs') : null;
    const proxy = await appProxy();
    const session = createSurfaceSession(global, Main, proxy, sender, child, lookupPid, clock, newRevealPath);
    check(session && await session.ready, 'could not bind for cancellation');
    const bus = proxy.get_connection();
    const destination = bus.get_unique_name();
    const iface = 'org.example.CachivacheTest';
    let received, cancelled, failed = false;
    const id = bus.signal_subscribe(null, iface, null, '/test', null,
        Gio.DBusSignalFlags.NO_MATCH_RULE, (connection, source, _path, _iface, member, args) => {
            if (member !== 'Stop' && member !== 'Mask')
                return;
            const delivered = GLib.get_monotonic_time();
            const [sequence] = args.deepUnpack();
            session.cancelThrough({connection, sender: source, sequence});
            received = {source, member, sequence};
            if (source === sender && sequence === cancelled?.sequence) {
                const label = cancelled.label;
                if (label.visible || label.is_mapped() || label.get_opacity() !== 0 || !cancelled.watch.retired())
                    failed = true;
                cancelled.delivered = delivered;
            }
        });

    async function interrupt(member, sequence, foreign = false) {
        received = null;
        if (foreign)
            bus.emit_signal(destination, '/test', iface, member, new GLib.Variant('(u)', [sequence]));
        else
            send(`${member.toLowerCase()} ${destination} ${sequence}`);
        await waitFor(() => received, 'missing interruption');
        check(received.source === (foreign ? destination : sender) &&
            received.member === member && received.sequence === sequence, 'wrong interruption');
    }

    try {
        // Stop overtakes the first request. Neither that late request nor
        // the next cancelled request can place a label again.
        await interrupt('Stop', 1);
        for (const [member, sequence] of [['Stop', 2], ['Mask', 3]]) {
            const label = makeLabel();
            let handle, pixels, stream, shown = false, checked = false;
            cancelled = {label, sequence, delivered: 0};
            const paint = global.stage.connect('paint-view', () => {
                if (cancelled.delivered) {
                    if (label.is_mapped() || label.get_opacity() !== 0 || !cancelled.watch.retired())
                        failed = true;
                    checked = true;
                } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                    shown = true;
                }
            });
            try {
                const late = await revealMessage(send, session.revealPath, sequence - 1);
                let read = false;
                check(!session.prepare(late, [size], () => { read = true; }, label) && !read,
                    'cancelled request reached placement');
                const result = liveResult(sequence);
                const message = await revealMessage(send, session.revealPath, sequence);
                handle = allocate(label, check, {session, message, result});
                cancelled.watch = watchLabel(label);
                check(cancelled.watch.pending(), 'pending label exposed text');
                if (probe) {
                    pixels = probe.watchFrame(handle.rect, check, waitFor);
                    await pixels.baseline();
                    if (member === 'Mask' && GLib.getenv('CACHIVACHE_TEST_STREAM') === '1') {
                        const {watchStream} = await import('./wayland_stream.mjs');
                        stream = await watchStream(handle.rect, check);
                    }
                }
                if (visible) {
                    check(handle.reveal(), 'initial reveal failed');
                    await waitFor(() => shown, 'no paint before interruption');
                    check(cancelled.watch.shown(), 'visible text missing from accessibility tree');
                }
                if (pixels)
                    await pixels.visible();
                await stream?.visible();
                await interrupt(member, 99, true);
                await interrupt(member, sequence - 1);
                check(label.visible && label.get_opacity() === (visible ? 255 : 0),
                    'foreign or stale interruption retired the label');
                pixels?.arm(() => cancelled.delivered);
                await interrupt(member, sequence);
                check(cancelled.delivered && !failed && !handle.reveal(), 'late withdrawal on ' + member);
                global.stage.queue_redraw();
                await waitFor(() => checked, 'no paint after interruption');
                check(!failed && shown === visible, 'exposure after ' + member);
                if (pixels)
                    await pixels.retired(member);
                await stream?.retired(cancelled.delivered);
            } finally {
                pixels?.close();
                global.stage.disconnect(paint);
                handle?.cancel();
                label.destroy();
                await stream?.close();
            }
        }
        print('Accessibility check passed. Stop and mask cleared and detached the label.');
    } finally {
        bus.signal_unsubscribe(id);
        session.disable();
    }
}

// The sender is still authorized. A result can expire while the
// original D-Bus callback waits to run, before any surface exists.
async function checkQueuedExpiry(session, send, label, check, waitFor) {
    const result = liveResult(4, 50000);
    const message = await revealMessage(send, session.revealPath, result.sequence);
    await waitFor(() => clock.nowUs() >= result.expiresAtUs, 'result clock did not advance');

    let reads = 0;
    const expired = session.prepare(message, [size], () => {
        reads++;
        return result;
    }, label);
    check(!expired && reads === 1 && !label.is_mapped(), 'queued result outlived its deadline');

    // A retry must be refused before it can pick up a replacement's lifetime.
    const retry = session.prepare(message, [size], () => {
        reads++;
        return liveResult(result.sequence);
    }, label);
    check(!retry && reads === 1, 'replayed an expired result with a new deadline');
    print('Queue expiry check passed. An expired signal could not borrow a new deadline.');
}

// GTK waits for a second command after the fresh request. Stop and
// Mask must each take effect before the very next signal is handled.
function liveDelivery(extension, sender, session, label, sequence, check, expectRefusal, withdrawal) {
    const path = session.revealPath;
    const expected = [
        ['Reveal', sequence - 2], ['Stop', sequence - 2],
        ['Reveal', sequence - 1], ['Mask', sequence - 1],
        ['Reveal', sequence],
        ...(withdrawal ? [[withdrawal, sequence]] : []),
        ['Reveal', sequence + 1],
    ];
    let inFlight = null;
    const delivery = {
        count: 0, error: null, handle: null, delayed: null, onWithdrawal: null, onReplacement: null,
    };
    extension.listen(sender, (connection, source, address, _iface, member, args) => {
        const next = expected[delivery.count++];
        if (delivery.error)
            return;
        try {
            const number = args.deepUnpack()[0];
            check(next && member === next[0] && number === next[1] &&
                address === (member === 'Reveal' ? path : '/test'), 'unexpected GTK delivery');
            const message = {connection, sender: source, path: address, sequence: number};
            if (member !== 'Reveal' && number === sequence) {
                check(delivery.onWithdrawal, 'withdrawal before visible paint');
                delivery.onWithdrawal(message);
            } else if (member !== 'Reveal') {
                session.cancelThrough(message);
                expectRefusal(inFlight);
                inFlight = null;
            } else if (number < sequence) {
                inFlight = message;
            } else if (number === sequence)
                delivery.handle = allocate(label, check, {session, message, result: liveResult(sequence)});
            else {
                delivery.delayed = message;
                delivery.onReplacement?.();
            }
        } catch (error) {
            // A thrown signal handler alone would only log a GJS warning.
            delivery.error ??= error;
            delivery.onReplacement?.();
        }
    });
    return delivery;
}

// The last binding uses its fourth signal number for a second marked
// answer. Keep the first label's paint observer active throughout.
async function paintReplacement(session, label, message, oldStop, check, waitFor) {
    const watch = watchLabel(label, updatedWeather);
    const handle = allocate(label, check, {session, message, result: liveResult(message.sequence)});
    check(watch.pending(), 'replacement exposed text before reveal');
    let painted = false;
    const id = global.stage.connect('paint-view', () => {
        painted ||= label.is_mapped() && label.get_paint_opacity() === 255;
    });
    try {
        check(handle.reveal(), 'could not reveal replacement');
        await waitFor(() => painted, 'no replacement paint');
        check(watch.shown(), 'replacement text missing');
        // A delayed copy of the first Stop must leave the new answer alone.
        session.cancelThrough(oldStop);
        painted = false;
        global.stage.queue_redraw();
        await waitFor(() => painted, 'old Stop hid replacement');
        check(watch.shown(), 'old Stop cleared replacement text');
        return watch;
    } finally {
        global.stage.disconnect(id);
    }
}

// On GNOME 48 and 50 these internal calls run the real extension hooks
// without writing the enabled or disabled extension lists.
export async function checkLifecycle(child, sender, lookupPid, send, exchange, check, waitFor) {
    const {ExtensionState, ExtensionType} = await import('resource:///org/gnome/shell/misc/extensionUtils.js');
    const manager = Main.extensionManager;
    const uuid = 'cachivache-lifecycle@example.org';
    const dir = Gio.File.new_for_uri(import.meta.url).get_parent().get_child(uuid);
    const proxy = await appProxy();
    check(!manager.lookup(uuid), 'fixture already registered');
    const fixture = manager.createExtensionObject(uuid, dir, ExtensionType.PER_USER);
    async function enable(lookup) {
        fixture.stateObj.bindSession = onDisable =>
            createSurfaceSession(global, Main, proxy, sender, child, lookup, clock, newRevealPath, onDisable);
        await manager._callExtensionEnable(uuid);
        check(fixture.state === ExtensionState.ACTIVE && fixture.stateObj.session, 'enable failed');
        return fixture.stateObj.session;
    }
    async function disable(session, cleared) {
        const done = manager._callExtensionDisable(uuid);
        check(!fixture.stateObj.session && !fixture.stateObj.subscription &&
            !session.revealPath, 'disable left a binding active');
        if (cleared)
            check(cleared(), 'disable did not clear the label synchronously');
        await done;
        check(fixture.state === ExtensionState.INACTIVE, 'disable failed');
    }

    let release;
    try {
        await manager.loadExtension(fixture);
        check(fixture.state === ExtensionState.INITIALIZED && await manager._callExtensionInit(uuid),
            'could not initialize lifecycle fixture');
        // Let a real PID reply reach the old verifier after the replacement is ready.
        const old = await enable(async (...args) => {
            const pid = await lookupPid(...args);
            return new Promise(resolve => { release = () => resolve(pid); });
        });
        await waitFor(() => release, 'missing PID reply');
        await disable(old);

        // Delay GTK subscription until after a verified extension has
        // already disabled itself. Shell and the GTK child stay alive.
        const early = await enable(lookupPid);
        check(await early.ready, 'could not bind before early disable');
        const retiredPath = early.revealPath;
        let unexpected = false;
        fixture.stateObj.listen(sender, () => { unexpected = true; });
        await exchange(`sender-wait ${Gio.DBus.session.get_unique_name()} ${retiredPath}`, 'waiting');
        await disable(early);
        await exchange(null, `disabled ${retiredPath}`);
        await exchange('sender-disabled');
        check(!unexpected, 'unexpected delivery before early disable');
        print('Early disable check passed. A late subscriber stayed quiet.');

        // The first seven bindings reserve five numbers each in GTK.
        // On the last binding, request 39 replaces 38 without rebinding.
        let previous;
        for (const [sequence, visible, loseName, action] of [
            [3, false], [8, true], [13, true], [18, true, true], [23, true],
            [28, true, false, 'Stop'], [33, true, false, 'Mask'],
            [38, true, false, 'Replace'],
        ]) {
            const replace = action === 'Replace';
            const withdrawal = replace ? 'Stop' : action;
            let verified = false;
            const session = await enable(async (connection, name) => {
                const pid = await lookupPid(connection, name);
                verified = name === sender && pid === Number(child.get_identifier());
                return pid;
            });
            check(await session.ready && verified, 'could not verify after re-enable');
            if (!previous) {
                release();
                check(!await old.ready && !old.revealPath, 'late verification revived a binding');
            }
            const label = makeLabel();
            const watch = watchLabel(label);
            let replacement, replacementWatch, oldStop;
            let paint, shown = false, retired = false, checked = false, exposed = false;
            try {
                function expectRefusal(message) {
                    let read = false;
                    check(!session.prepare(message, [size], () => { read = true; }, label) && !read,
                        'stale or withdrawn GTK request reached placement');
                }
                const path = session.revealPath;
                if (previous) {
                    check(previous.delayed.path !== path, 'reused a reveal path');
                    expectRefusal(previous.delayed);
                    expectRefusal(await revealMessage(send, path, previous.sequence));
                }
                const delivery = liveDelivery(fixture.stateObj, sender, session, label, sequence,
                    check, expectRefusal, withdrawal);
                send(`sender-bind ${Gio.DBus.session.get_unique_name()} ${path}`);
                await waitFor(() => delivery.error || delivery.handle, 'missing live allocation');
                if (delivery.error)
                    throw delivery.error;
                const {handle} = delivery;
                const cleared = () => !label.is_mapped() && label.get_opacity() === 0 && watch.retired();
                paint = global.stage.connect('paint-view', () => {
                    if (retired) {
                        exposed ||= !cleared();
                        checked = true;
                    } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                        shown = true;
                    }
                });
                if (visible) {
                    check(handle.reveal(), 'fresh reveal failed');
                    await waitFor(() => shown, 'missing fresh paint');
                    if (previous?.lostName)
                        print('Recovery check passed. Only a fresh binding painted after name recovery.');
                }
                if (withdrawal) {
                    delivery.onWithdrawal = message => {
                        check(label.is_mapped() && label.get_paint_opacity() === 255 && watch.shown(),
                            'visible answer disappeared before stage withdrawal');
                        oldStop = message;
                        session.cancelThrough(message);
                        // Check inside the signal handler, before another
                        // paint or extension disable could hide a late clear.
                        check(cleared() && !handle.reveal(), 'late stage withdrawal on ' + withdrawal);
                        retired = true;
                    };
                    const command = withdrawal === 'Stop' ? 'sender-dismiss' : 'sender-mask';
                    await exchange(replace ? 'sender-replace' : command);
                    await waitFor(() => delivery.error || retired, 'missing stage withdrawal');
                    if (delivery.error)
                        throw delivery.error;
                    global.stage.queue_redraw();
                    await waitFor(() => checked, 'missing paint after stage withdrawal');
                    check(!exposed && cleared() && session.revealPath === path &&
                        fixture.stateObj.subscription, 'withdrawal leaked text or disabled the helper');
                    if (!replace)
                        print('Visible ' + withdrawal + ' check passed. Stage and label cleared.');
                }
                if (replace) {
                    check(!delivery.delayed, 'Working revealed the replacement');
                    // Wake on the reply so the test's 25 ms polling interval
                    // does not delay placement of an already available answer.
                    await waitForEvent(resolve => {
                        delivery.onReplacement = resolve;
                        send('sender-finish');
                    }, 'missing replacement');
                    delivery.onReplacement = null;
                } else {
                    send(withdrawal ? 'sender-hold-empty' : 'sender-hold');
                    await waitFor(() => delivery.error || delivery.delayed, 'missing held signal');
                }
                if (delivery.error)
                    throw delivery.error;
                if (replace) {
                    replacement = makeLabel(updatedWeather);
                    replacementWatch = await paintReplacement(session, replacement, delivery.delayed,
                        oldStop, check, waitFor);
                    await exchange('sender-pair');
                    check(!exposed && cleared() && session.revealPath === path && replacementWatch.shown(),
                        'replacement revived the first label or lost the binding');
                }
                previous = {delayed: delivery.delayed, sequence, lostName: loseName};
                if (loseName) {
                    // Observe the same notification after the session's own
                    // handler. Waiting a frame could hide a late unsubscribe.
                    let clean = false;
                    const observer = proxy.connect_after('notify::g-name-owner', () => {
                        retired = true;
                        clean = !session.revealPath && !fixture.stateObj.subscription && cleared();
                    });
                    try {
                        await exchange('release-name');
                        await waitFor(() => retired, 'missing name loss notification');
                        check(clean && !proxy.get_name_owner() && fixture.state === ExtensionState.ACTIVE,
                            'owner loss left the listener or label active');
                    } finally {
                        proxy.disconnect(observer);
                    }
                } else {
                    retired = true;
                    await disable(session, () => cleared() && (!replacement || replacementWatch.retired()));
                }
                // Wait for GTK's own notification. No pipe command resets it.
                await exchange(null, `disabled ${path}`);
                expectRefusal(delivery.delayed);
                // A separate one-shot listener proves the old address was
                // exercised even when the extension correctly hears nothing.
                // Send the synthetic probe independently of the retired sender.
                const number = loseName ? sequence + 2 : sequence + 1;
                const probe = await revealMessage(send, path, number);
                check(probe.sender === sender && probe.path === path && probe.sequence === number,
                    'wrong teardown probe');
                expectRefusal(probe);
                check(!handle.reveal(), 'disabled request could still reveal');
                checked = false;
                global.stage.queue_redraw();
                await waitFor(() => checked, 'missing paint after disable');
                check(delivery.count === (withdrawal ? 7 : 6) && !delivery.error,
                    'listener survived disable or extra GTK signal');
                check(!exposed && shown === visible, 'unexpected lifecycle paint');
                if (replace) {
                    check(replacementWatch.retired() && !replacement.is_mapped(),
                        'replacement returned after disable');
                    print('Replacement check passed. Only the second answer survived the stale Stop.');
                }
                if (loseName) {
                    print('Name loss check passed. The former owner could not reach the listener.');
                    // Recover the same unique owner while the extension is
                    // still active. Ownership alone must revive neither end.
                    await exchange('reclaim-name');
                    await waitFor(() => proxy.get_name_owner() === sender, 'missing original owner');
                    await exchange('sender-disabled');
                    expectRefusal(delivery.delayed);
                    const replay = await revealMessage(send, path, number);
                    check(replay.sender === sender && replay.path === path && replay.sequence === number,
                        'wrong recovery probe');
                    expectRefusal(replay);
                    checked = false;
                    global.stage.queue_redraw();
                    await waitFor(() => checked, 'missing paint after reclaim');
                    check(fixture.state === ExtensionState.ACTIVE && !session.revealPath &&
                        !fixture.stateObj.subscription && delivery.count === 6 && cleared() && !exposed,
                        'reclaim revived the retired binding');
                    await disable(session, cleared);
                }
            } finally {
                if (paint)
                    global.stage.disconnect(paint);
                session.disable();
                replacement?.destroy();
                label.destroy();
            }
        }
        // Probe last. Trying to queue while unbound itself clears a
        // pending callback and could otherwise mask a missed reset.
        await exchange('sender-disabled');
    } finally {
        release?.();
        await manager.unloadExtension(fixture);
    }
    check(!manager.lookup(uuid), 'fixture still registered');
}

// Observe only the private fixture's name. Do not start the app or
// fetch properties. The test process and sender were checked by the caller.
export async function checkOwner(child, sender, lookupPid, send, visible, check, waitFor) {
    const proxy = await appProxy();
    const bind = process => createSurfaceSession(global, Main, proxy, sender, process, lookupPid, clock, newRevealPath);
    // Keep a second child alive while checking the real app's bus name.
    const other = Gio.Subprocess.new(['/usr/bin/cat'], Gio.SubprocessFlags.STDIN_PIPE);
    try {
        const wrong = bind(other);
        check(wrong && !await wrong.ready, 'accepted the owner for a different launch');
    } finally {
        other.get_stdin_pipe().close(null);
        await other.wait_check_async(null);
    }
    print('Launch check passed. The app name alone could not authorize another child.');
    const expiring = bind(child);
    check(expiring && await expiring.ready, 'could not bind for expiry');
    const pending = makeLabel();
    let painted = false;
    const watch = global.stage.connect('paint-view', () => {
        if (pending.is_mapped() && pending.get_paint_opacity() === 255)
            painted = true;
    });
    try {
        const result = liveResult(1, 500000);
        const message = await revealMessage(send, expiring.revealPath, 1);
        const handle = allocate(pending, check, {session: expiring, message, result});
        if (visible) {
            check(handle.reveal(), 'cannot reveal before expiry');
            await waitFor(() => painted, 'no visible paint before expiry');
        }
        check(pending.visible && clock.nowUs() < result.expiresAtUs, 'label retired early');
        await waitFor(() => !pending.visible, 'deadline did not retire the label');
        check(painted === visible && clock.nowUs() >= result.expiresAtUs && !pending.is_mapped() &&
            pending.get_opacity() === 0 && !handle.reveal(), 'expired label revived');
        print('Expiry check passed. The deadline retired the label.');
    } finally {
        global.stage.disconnect(watch);
        expiring.disable();
        pending.destroy();
    }
    let delayed;
    for (const exit of [false, true]) {
        const session = bind(child);
        check(session && await session.ready, 'could not bind the fixture owner');
        const label = makeLabel();
        let paint, shown = false, checked = false, exposed = false, disabled = false;
        try {
            // Repeat the first request after disable and rebind. A fresh
            // actor and free space must not let an old request through.
            for (const sequence of exit ? [2, 1] : [99]) {
                const invalid = await revealMessage(exit ? send : null, session.revealPath, sequence);
                check(invalid.sender === (exit ? sender : proxy.get_connection().get_unique_name()) &&
                    invalid.sequence === sequence, 'wrong test signal');
                let observed = false;
                const refused = session.prepare(invalid, [size], () => { observed = true; }, label);
                check(!refused && !observed, 'unauthorized or replayed request reached placement');
            }
            if (exit) {
                // Dispatch the held callback only after re-verifying the
                // same live child. Its number was never spent.
                let observed = false;
                check(delayed.sender === sender && delayed.sequence === 3 &&
                    delayed.connection === proxy.get_connection() && delayed.path !== session.revealPath,
                    'wrong delayed signal');
                check(!session.prepare(delayed, [size], () => { observed = true; }, label) && !observed,
                    'accepted an undelivered reveal from a retired binding');
                await checkQueuedExpiry(session, send, label, check, waitFor);
            }
            const result = liveResult(exit ? 5 : 2);
            const message = await revealMessage(send, session.revealPath, result.sequence);
            const handle = allocate(label, check, {session, message, result});
            paint = global.stage.connect('paint-view', () => {
                if (disabled || proxy.get_name_owner() !== sender) {
                    checked = true;
                    if (label.is_mapped() || label.get_opacity() !== 0)
                        exposed = true;
                } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                    shown = true;
                }
            });
            if (exit)
                print('Rebind check passed. Refused the delayed reveal and accepted a fresh one.');
            if (visible) {
                check(handle.reveal(), 'could not show the label');
                await waitFor(() => shown, 'no paint before teardown');
            }
            if (exit) {
                send('quit');
                await waitFor(() => !proxy.get_name_owner(), 'app name still owned');
            } else {
                delayed = await revealMessage(send, session.revealPath, 3);
                session.disable();
                disabled = true;
            }
            check(!label.visible && !label.is_mapped() && label.get_opacity() === 0,
                'owner teardown missed the label');
            global.stage.queue_redraw();
            await waitFor(() => checked, 'no paint after teardown');
            check(!exposed && !handle.reveal() && shown === visible, 'stale reveal after teardown');
        } finally {
            if (paint)
                global.stage.disconnect(paint);
            session.disable();
            label.destroy();
        }
    }
}

function appProxy() {
    const flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES;
    return Gio.DBusProxy.new(Gio.DBus.session, flags, null,
        APP_ID, '/io/github/sergiopesch/Cachivache',
        'org.freedesktop.Application', null);
}

// Exercise the real entry point in the disposable session. An empty
// configuration directory keeps the supervisor and all services off.
export async function checkAppLaunch(lookupPid, check, waitFor) {
    const proxy = await appProxy();
    check(!proxy.get_name_owner(), 'app already running on the test bus');
    const desktop = Gio.File.new_for_uri(import.meta.url).get_parent().get_parent();
    const launcher = new Gio.SubprocessLauncher({flags: Gio.SubprocessFlags.NONE});
    launcher.setenv('XDG_CONFIG_HOME', GLib.dir_make_tmp('cv-config-XXXXXX'), true);
    launcher.unsetenv('CACHIVACHE_PYTHON');
    const children = [];
    function launch() {
        const child = launcher.spawnv([desktop.get_child('cachivache-app').get_path(), '--background']);
        children.push(child);
        return child;
    }
    const bind = child => createSurfaceSession(global, Main, proxy, proxy.get_name_owner(),
        child, lookupPid, clock, newRevealPath);
    // Owning the name can precede do_startup and its SIGTERM handler.
    // Wait for an app main-loop reply on this verified unique connection.
    async function ready(sender) {
        const actions = await proxy.get_connection().call(sender, proxy.get_object_path(),
            'org.gtk.Actions', 'List', null, null, Gio.DBusCallFlags.NO_AUTO_START, 2000, null);
        check(actions.deepUnpack()[0].includes('quit'), 'desktop actions missing');
    }
    const label = makeLabel();
    let session, replacement, handle, mapped = 0, focused = 0, painted = false;
    const map = global.window_manager.connect('map', () => mapped++);
    const focus = global.display.connect('notify::focus-window', () => focused++);
    const paint = global.stage.connect('paint-view', () => {
        if (label.is_mapped() && label.get_paint_opacity() === 255)
            painted = true;
    });
    try {
        const primary = launch();
        await waitFor(() => proxy.get_name_owner(), 'missing desktop owner');
        const first = proxy.get_name_owner();
        session = bind(primary);
        check(session && await session.ready, 'launcher lost its process identity');

        await ready(first);
        const second = launch();
        const forwarded = bind(second);
        check(forwarded && !await forwarded.ready, 'forwarded launch inherited the primary');
        await second.wait_check_async(null);
        check(proxy.get_name_owner() === first, 'forwarding changed owner');
        // The desktop entry point has no request interface. Simulate
        // the bus callback here, using the verified launch.
        const message = {connection: proxy.get_connection(), sender: first, path: session.revealPath, sequence: 1};
        handle = allocate(label, check, {session, message, result: liveResult(1)});
        check(handle.reveal(), 'primary could not reveal');
        await waitFor(() => painted, 'no visible paint');

        primary.send_signal(15);
        await primary.wait_check_async(null);
        await waitFor(() => !proxy.get_name_owner(), 'primary retained its name');
        check(!label.visible && !label.is_mapped(), 'label survived exit');
        const next = launch();
        await waitFor(() => proxy.get_name_owner(), 'missing replacement');
        check(proxy.get_name_owner() !== first, 'replacement reused the sender');
        const secondOwner = proxy.get_name_owner();
        replacement = bind(next);
        check(replacement && await replacement.ready, 'new launch did not verify');
        await ready(secondOwner);
        check(!handle.reveal() && !label.visible, 'old label returned on restart');
        const fresh = makeLabel();
        try {
            const request = liveResult(1);
            const nextMessage = {...message, sender: secondOwner, path: replacement.revealPath};
            check(!session.prepare({...message, sequence: 2}, [size], () => request, fresh),
                'old session accepted a new request');
            check(!replacement.prepare(message, [size], () => request, fresh), 'accepted a stale sender');
            const pending = replacement.prepare(nextMessage, [size], () => request, fresh);
            check(pending, 'new session refused the same request');
            pending.cancel();
        } finally {
            fresh.destroy();
        }
        next.send_signal(15);
        await next.wait_check_async(null);
        check(!mapped && !focused, 'background launch mapped a window or changed focus');
    } finally {
        global.stage.disconnect(paint);
        global.display.disconnect(focus);
        global.window_manager.disconnect(map);
        session?.disable();
        replacement?.disable();
        label.destroy();
        for (const child of children) {
            if (child.get_identifier())
                child.force_exit();
            await child.wait_check_async(null).catch(() => {});
        }
    }
}
