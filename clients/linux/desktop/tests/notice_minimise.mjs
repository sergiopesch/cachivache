// GNOME Shell --automation-script, only in a disposable headless session.
import {planReuse} from '../shell/snapshot.mjs';
import {createReuseGuard} from '../shell/withdrawal.mjs';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {createTestWindow, destroyTestWindows, sleep, waitTestWindows} from 'resource:///org/gnome/shell/ui/scripting.js';

async function waitFor(condition) {
    for (let i = 0; i < 100; i++) {
        if (condition())
            return;
        await sleep(25);
    }
    throw new Error('Window did not reach the expected state');
}

async function createHelper(maximized) {
    await createTestWindow({maximized, width: 640, height: 680, alpha: false});
    await waitTestWindows();
    const helper = global.get_window_actors().find(a =>
        a.get_meta_window().get_wm_class() === 'org.gnome.Shell.PerfHelper');
    if (!helper)
        throw new Error('Missing opaque test window');
    return helper;
}

async function pinHelper(win) {
    const helper = await createHelper(false);
    const top = helper.get_meta_window();
    await waitFor(() => top.has_focus() && top.get_frame_rect().height >= 680);
    await waitFor(() => win.get_frame_rect().height > 500);
    win.move_frame(false, 110, 120);
    top.move_frame(false, 750, 100);
    top.make_above();
    win.activate(global.get_current_time());
    await waitFor(() => top.is_above() && win.has_focus() && top.get_frame_rect().x >= 700);
    await sleep(350);
    if (!win.has_focus())
        throw new Error('Results did not keep focus after setup');
    let changed = false;
    const signal = global.display.connect('notify::focus-window', () => {
        changed ||= global.display.focus_window !== win;
    });
    return {helper, checkFocus() {
        global.display.disconnect(signal);
        if (changed || !win.has_focus())
            throw new Error('Focus left Results during the overlay test');
    }};
}

async function coverResults(actor, partial, pinned = null) {
    const helper = pinned?.helper ?? await createHelper(!partial);
    const top = helper.get_meta_window();
    const results = actor.get_meta_window();
    // The private child PID and unique actor identify only our fixture.
    // Compare the offline Shell guard with GTK without hiding the actor
    // or sending a withdrawal that could affect the measured replies.
    const request = {};
    const observe = () => ({stable: true, context: request, verifiedTarget: results});
    const plan = () => planReuse(global, Main, [results.get_buffer_rect()], observe());
    let withdrawn = false;
    let reuse;
    if (pinned) {
        reuse = plan();
        if (!reuse || !results.has_focus())
            throw new Error('Expected clear Results before overlap');
        const arm = createReuseGuard(global.stage, () => { withdrawn = true; });
        if (!arm(request, reuse, observe))
            throw new Error('Could not arm the Shell guard');
    }
    if (partial && !pinned)
        await waitFor(() => top.has_focus() && top.get_frame_rect().height >= 680);
    function moveOverView() {
        // Keep 30 logical pixels of the title bar exposed.
        const r = results.get_frame_rect();
        top.move_frame(false, r.x - 80, r.y + 30);
    }
    function covered() {
        const target = results.get_frame_rect();
        const cover = top.get_frame_rect();
        if (partial) {
            if (cover.y !== target.y + 30)
                return false;
            target.y += 30;
            target.height -= 30;
        }
        return actor.visible && !results.minimized && helper.visible &&
            helper.opacity === 255 && helper.scale_x === 1 && helper.scale_y === 1 &&
            (pinned ? results.has_focus() && top.is_above() : top.has_focus()) &&
            global.display.sort_windows_by_stacking([results, top])[1] === top &&
            cover.contains_rect(target);
    }

    if (pinned) {
        let first = null;
        const paint = global.stage.connect('paint-view', () => {
            if (first === null && covered())
                first = withdrawn;
        });
        try {
            moveOverView();
            await waitFor(() => first !== null);
            if (!first)
                throw new Error('Shell missed the first covered paint');
        } finally {
            global.stage.disconnect(paint);
        }
    } else if (partial) {
        moveOverView();
    }
    await waitFor(covered);
    if (pinned && (!withdrawn || plan()))
        throw new Error('Shell allowed overlap');
    // Observe the compositor without scheduling frames for the covered client.
    let stayedCovered = true;
    const id = global.stage.connect('after-paint', () => {
        stayedCovered &&= covered();
    });
    return async () => {
        global.stage.disconnect(id);
        if (!stayedCovered || !covered())
            throw new Error('Notice did not stay covered');
        pinned?.checkFocus();
        await destroyTestWindows();
        await waitFor(() => !global.get_window_actors().includes(helper));
        if (pinned && (reuse.revalidate(observe()) || !plan()))
            throw new Error('Expected only a fresh plan to work after uncovering');
    };
}

export async function run() {
    if (!global.backend.is_headless() || GLib.getenv('WAYLAND_DISPLAY') !== 'cv-target-test' ||
        GLib.getenv('GSETTINGS_BACKEND') !== 'memory')
        throw new Error('Private session required');
    Main.overview.hide();
    await waitFor(() => !Main.overview.visible && !Main.overview.visibleTarget);
    const fixture = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('notice_map.py');
    const focus = GLib.getenv('NOTICE_FOCUS') === '1';
    const above = GLib.getenv('NOTICE_ABOVE') === '1';
    if (focus && above)
        throw new Error('Choose only one notice fixture');
    const mode = focus ? '--focus' : above ? '--above' : '--minimise';
    const child = Gio.Subprocess.new(['/usr/bin/python3', fixture.get_path(), mode],
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
    const input = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
    let uncover, pinned;
    let hidden = 0, covered = 0, partial = 0, restored = 0;
    try {
        for (;;) {
            const [line] = await input.read_line_async(GLib.PRIORITY_DEFAULT, null);
            if (line === null)
                break;
            const command = new TextDecoder().decode(line);
            if (focus && command === 'other') {
                await createTestWindow({width: 240, height: 180, alpha: false});
                await waitTestWindows();
                await waitFor(() => global.display.focus_window?.get_wm_class() === 'org.gnome.Shell.PerfHelper');
                child.get_stdin_pipe().write_all(new TextEncoder().encode('ok\n'), null);
                continue;
            }
            if (!['minimise', 'cover', 'partial', 'pin', 'above', 'restore', 'return'].includes(command)) {
                print(command);
                continue;
            }
            const actors = global.get_window_actors().filter(actor =>
                actor.get_meta_window().get_pid() === Number(child.get_identifier()));
            if (actors.length !== 1)
                throw new Error('Expected just the shared window');
            const [actor] = actors;
            const win = actor.get_meta_window();
            if (above && command === 'pin') {
                pinned = await pinHelper(win);
            } else if (above && command === 'above') {
                if (!pinned)
                    throw new Error('Missing pinned helper');
                uncover = await coverResults(actor, true, pinned);
                pinned = null;
                partial++;
            } else if (focus && command === 'return') {
                win.activate(global.get_current_time());
                await waitFor(() => win.has_focus());
                await destroyTestWindows();
                restored++;
            } else if (command === 'minimise') {
                win.minimize();
                await waitFor(() => win.minimized && !actor.visible);
                hidden++;
            } else if (command === 'cover' || command === 'partial') {
                uncover = await coverResults(actor, command === 'partial');
                if (command === 'partial')
                    partial++;
                else
                    covered++;
            } else {
                if (uncover) {
                    await uncover();
                    uncover = null;
                } else {
                    if (!win.minimized || actor.visible)
                        throw new Error('Results restored itself');
                    win.unminimize();
                    win.activate(global.get_current_time());
                    await waitFor(() => !win.minimized && actor.visible);
                }
                await waitFor(() => win.has_focus());
                restored++;
            }
            child.get_stdin_pipe().write_all(new TextEncoder().encode('ok\n'), null);
        }
        await child.wait_check_async(null);
        if (focus) {
            if (restored !== 6)
                throw new Error('Missing focus transitions');
            print('Revealed notice checks passed');
            return;
        }
        if (above) {
            if (partial !== 2 || restored !== 2)
                throw new Error('Missing pinned window checks');
            print('Shell rejected both pinned overlaps');
            return;
        }
        if (hidden !== 2 || covered !== 2 || partial !== 2 || restored !== 6)
            throw new Error('Missing window transitions');
        print('Minimised and covered notice checks passed');
    } finally {
        child.get_stdin_pipe().close(null);
    }
}
