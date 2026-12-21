// Private session fixture. The control exchange must not keep the
// publication watch and writer alive while the trial peer is silent.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {clock} from '../shell/clock.mjs';

Gio._promisify(Gio.DataInputStream.prototype, 'read_line_async', 'read_line_finish');
Gio._promisify(Gio.OutputStream.prototype, 'write_all_async', 'write_all_finish');

export async function observeTrial(headers, output, serial, deadline) {
    if (!Number.isSafeInteger(deadline) || deadline <= clock.nowUs())
        throw new Error('Expired notice publication');

    const cancel = new Gio.Cancellable();
    const disarm = clock.at(deadline, () => cancel.cancel());
    if (!disarm)
        throw new Error('Cannot arm notice deadline');
    try {
        const observed = new TextEncoder().encode('observed\n');
        await headers.write_all_async(observed, GLib.PRIORITY_DEFAULT, cancel);
        if (clock.nowUs() >= deadline)
            throw new Error('Expired notice publication');
        const [line] = await output.read_line_async(GLib.PRIORITY_DEFAULT, cancel);
        if (line === null)
            throw new Error('Hub closed before its reply');
        const trial = JSON.parse(new TextDecoder().decode(line));
        if (!Array.isArray(trial) || trial.length !== 2 || trial[0] !== serial ||
            typeof trial[1] !== 'string' || clock.nowUs() >= deadline)
            throw new Error('Unexpected publication sequence or deadline');
        return trial[1];
    } finally {
        disarm();
    }
}
