// Opt-in only, inside the private headless frame test. The reader reports
// transitions it sampled, not every frame in the compositor's queue.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {sleep} from 'resource:///org/gnome/shell/ui/scripting.js';

export async function watchStream({x, y, width, height}, check) {
    const bus = Gio.DBus.session;
    const service = 'org.gnome.Mutter.ScreenCast';
    const pid = await bus.call('org.freedesktop.DBus', '/org/freedesktop/DBus',
        'org.freedesktop.DBus', 'GetConnectionUnixProcessID', new GLib.Variant('(s)', [service]),
        null, Gio.DBusCallFlags.NONE, 1000, null);
    check(global.backend.is_headless() && global.display.get_n_monitors() === 1 &&
        pid.deepUnpack()[0] === new Gio.Credentials().get_unix_pid() &&
        GLib.getenv('WAYLAND_DISPLAY') === 'cv-target-test' &&
        GLib.getenv('GSETTINGS_BACKEND') === 'memory' && GLib.getenv('XDG_RUNTIME_DIR') === '/tmp/run' &&
        width === 320 && height === 88, 'private compositor required');

    async function call(path, iface, method, args = null) {
        const reply = await bus.call(service, path, service + iface, method, args,
            null, Gio.DBusCallFlags.NONE, 2000, null);
        return reply.deepUnpack()[0];
    }

    const session = await call('/org/gnome/Mutter/ScreenCast', '', 'CreateSession',
        new GLib.Variant('(a{sv})', [{}]));
    let child, lines;
    async function close() {
        if (child?.get_identifier())
            child.force_exit();
        await call(session, '.Session', 'Stop');
    }

    async function next(state) {
        const [line] = await lines.read_line_async(GLib.PRIORITY_DEFAULT, null);
        check(line, 'reader stopped before ' + state);
        const [name, ...times] = new TextDecoder().decode(line).split(' ');
        check(name === state, 'unexpected stream sample for ' + state);
        return times.map(Number);
    }

    try {
        await call(session, '.Session', 'RecordArea',
            new GLib.Variant('(iiiia{sv})', [x, y, width, height, {}]));
        await call(session, '.Session', 'Start');
        child = Gio.Subprocess.new(['/run/reader'], Gio.SubprocessFlags.STDOUT_PIPE);
        lines = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
        // No session manager. Both private ports must first appear.
        for (let attempt = 0; attempt < 50; attempt++) {
            const link = Gio.Subprocess.new(['pw-link', 'gnome-shell:output_1', 'reader:input_1'],
                Gio.SubprocessFlags.STDERR_SILENCE);
            await new Promise(resolve => link.wait_async(null, resolve));
            if (link.get_successful())
                break;
            check(attempt < 49, 'cannot link private stream');
            await sleep(30);
        }
        global.stage.queue_redraw();
        await next('baseline');
    } catch (error) {
        await close();
        throw error;
    }
    return {
        close,
        async visible() {
            await next('visible');
        },
        async retired(delivered) {
            const [lastChanged, clean] = await next('retired');
            check(lastChanged > 0 && lastChanged < delivered && clean > delivered,
                'stream timestamps do not bracket Mask');
            print('Stream check passed. Clean sample after Mask (us): ' + (clean - delivered));
        },
    };
}
