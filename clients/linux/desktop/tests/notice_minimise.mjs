// GNOME Shell --automation-script, only in a disposable headless session.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {sleep} from 'resource:///org/gnome/shell/ui/scripting.js';

async function waitFor(condition) {
    for (let i = 0; i < 100; i++) {
        if (condition())
            return;
        await sleep(25);
    }
    throw new Error('Window did not reach the expected state');
}

export async function run() {
    if (!global.backend.is_headless() || GLib.getenv('WAYLAND_DISPLAY') !== 'cv-target-test' ||
        GLib.getenv('GSETTINGS_BACKEND') !== 'memory')
        throw new Error('Private session required');
    Main.overview.hide();
    await waitFor(() => !Main.overview.visible && !Main.overview.visibleTarget);
    const fixture = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('notice_map.py');
    const child = Gio.Subprocess.new(['/usr/bin/python3', fixture.get_path(), '--minimise'],
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
    const input = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
    let hidden = 0, restored = 0;
    try {
        for (;;) {
            const [line] = await input.read_line_async(GLib.PRIORITY_DEFAULT, null);
            if (line === null)
                break;
            const command = new TextDecoder().decode(line);
            if (command !== 'minimise' && command !== 'restore') {
                print(command);
                continue;
            }
            const actors = global.get_window_actors().filter(actor =>
                actor.get_meta_window().get_pid() === Number(child.get_identifier()));
            if (actors.length !== 1)
                throw new Error('Expected just the shared window');
            const [actor] = actors;
            const win = actor.get_meta_window();
            if (command === 'minimise') {
                win.minimize();
                await waitFor(() => win.minimized && !actor.visible);
                hidden++;
            } else {
                if (!win.minimized || actor.visible)
                    throw new Error('Results restored itself');
                win.unminimize();
                await waitFor(() => !win.minimized && actor.visible);
                restored++;
            }
            child.get_stdin_pipe().write_all(new TextEncoder().encode('ok\n'), null);
        }
        await child.wait_check_async(null);
        if (hidden !== 2 || restored !== 2)
            throw new Error('Missing window transitions');
        print('Minimised notice checks passed');
    } finally {
        child.get_stdin_pipe().close(null);
    }
}
