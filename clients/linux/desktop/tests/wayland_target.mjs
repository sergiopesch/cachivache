// GNOME Shell --automation-script, only in a disposable headless session.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {sleep} from 'resource:///org/gnome/shell/ui/scripting.js';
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

async function busQuery(method, name) {
    const result = await Gio.DBus.session.call('org.freedesktop.DBus',
        '/org/freedesktop/DBus', 'org.freedesktop.DBus', method,
        new GLib.Variant('(s)', [name]), null, Gio.DBusCallFlags.NONE, 1000, null);
    return result.deepUnpack()[0];
}

export async function run() {
    check(GLib.getenv('WAYLAND_DISPLAY') === 'cv-target-test' &&
        GLib.getenv('GSETTINGS_BACKEND') === 'memory', 'private session required');
    Main.overview.hide();
    await waitFor(() => !Main.overview.visible && !Main.overview.visibleTarget, 'overview still active');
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
        const pid = await busQuery('GetConnectionUnixProcessID', sender);
        check(pid === Number(child.get_identifier()), 'unexpected fixture process');
        const peer = {sender, owner, pid, statusId};
        const matches = w => matchesResultsWindow(Meta, w, peer);
        const created = new Map(), focused = new Set();
        let mapped = 0, matched = 0;
        let alreadyMapped = false, firstFrame = false, focusedByFirstFrame = false;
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
                signals.push([actor, actor.connect('first-frame', () => {
                    firstFrame = true;
                    focusedByFirstFrame = focused.has(w) || w.has_focus();
                })]);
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
        for (const command of ['waiting', 'waiting', 'clear']) {
            send(command);
            const [reply] = await stream.read_line_async(GLib.PRIORITY_DEFAULT, null);
            check(new TextDecoder().decode(reply) === 'updated', 'missing tray update');
            const suffix = command === 'clear' ? 'error' : 'error-results';
            for (const prop of ['IconName', 'AttentionIconName']) {
                const result = await Gio.DBus.session.call(sender, '/StatusNotifierItem',
                    'org.freedesktop.DBus.Properties', 'Get',
                    new GLib.Variant('(ss)', ['org.kde.StatusNotifierItem', prop]),
                    null, Gio.DBusCallFlags.NONE, 1000, null);
                const icon = result.deepUnpack()[0].deepUnpack();
                check(icon === `io.github.sergiopesch.Cachivache-${suffix}-symbolic`, 'wrong tray icon');
            }
            await sleep(100);
            check(mapped === 1 && !focused.size && global.display.focus_window === other,
                'background tray update mapped a window or changed focus');
        }
        print('Tray check passed. No extra maps or focus changes.');
        send('result');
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
    } finally {
        for (const [obj, id] of signals)
            obj.disconnect(id);
        child.get_stdin_pipe().close(null);
        await child.wait_check_async(null);
    }
}
