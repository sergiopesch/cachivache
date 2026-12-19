// Private Shell session only. Never accept app content or publish a bus API.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {planShellSurface} from '../shell/snapshot.mjs';
import {createSurfaceSession} from '../shell/owner.mjs';
import {APP_ID} from '../shell/target.mjs';
import {prepareSurface} from '../shell/surface.mjs';

const size = {width: 320, height: 88};

function makeLabel() {
    return new St.Label({
        text: 'Weather   14 °C', reactive: false, can_focus: false,
        opacity: 0, clip_to_allocation: true,
        style: 'background-color: #183345; color: white; border-radius: 18px; padding: 20px; font-size: 22px;',
    });
}

function allocate(label, check, {session, main = Main, monitor} = {}) {
    const context = {};
    const observe = () => ({stable: true, context, monitor});
    const handle = session ? session.prepare([size], observe, label)
        : prepareSurface(global, main, [size], observe, label);
    check(handle, 'no room for the test surface');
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
    const left = mixed ? 1501 : 1201;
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

export async function checkSurface(other, check, waitFor) {
    const label = makeLabel();
    let handle, paint, focusChanged = false;
    const focus = global.stage.connect('notify::key-focus', () => { focusChanged = true; });
    let withdrawals = 0, visible = false, overlap = false, exposed = false, clear = false;
    try {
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
        other.maximize(Meta.MaximizeFlags.BOTH);
        await waitFor(() => {
            const frame = other.get_frame_rect();
            return frame.x === area.x && frame.y === area.y &&
                frame.width === area.width && frame.height === area.height;
        }, 'fixture did not fill the work area');
        check(!planShellSurface(global, Main, [size], {stable: true, context: {}}, label),
            'accepted a surface over a maximized window');
        print('Refusal check passed. Maximized blocker left no room.');
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        handle?.cancel();
        label.destroy();
        global.stage.disconnect(focus);
    }
    check(!focusChanged, 'Shell key focus changed');
}

// Observe only the private fixture's name. Do not start the app or
// fetch properties. The test process and sender were checked by the caller.
export async function checkOwner(child, sender, lookupPid, quit, visible, check, waitFor) {
    const flags = Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES;
    const proxy = await Gio.DBusProxy.new(Gio.DBus.session, flags, null,
        APP_ID, '/io/github/sergiopesch/Cachivache',
        'org.freedesktop.Application', null);
    const bind = process => createSurfaceSession(global, Main, proxy, sender, process, lookupPid);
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
    for (const exit of [false, true]) {
        const session = bind(child);
        check(session && await session.ready, 'could not bind the fixture owner');
        const label = makeLabel();
        let paint, shown = false, checked = false, exposed = false, disabled = false;
        try {
            const handle = allocate(label, check, {session});
            paint = global.stage.connect('paint-view', () => {
                if (disabled || proxy.get_name_owner() !== sender) {
                    checked = true;
                    if (label.is_mapped() || label.get_opacity() !== 0)
                        exposed = true;
                } else if (label.is_mapped() && label.get_paint_opacity() === 255) {
                    shown = true;
                }
            });
            await waitFor(() => label.has_allocation(), 'missing label allocation');
            if (visible) {
                check(handle.reveal(), 'could not show the label');
                await waitFor(() => shown, 'no paint before teardown');
            }
            if (exit) {
                quit();
                await waitFor(() => !proxy.get_name_owner(), 'app name still owned');
            } else {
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
