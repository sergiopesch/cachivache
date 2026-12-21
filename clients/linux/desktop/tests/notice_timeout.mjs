// Display-free Linux check. Keep the peer open through the deadline so
// neither EOF nor peer teardown can release a stuck operation.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import {observeTrial} from './notice_exchange.mjs';

function pair() {
    const address = new Gio.UnixSocketAddress({
        address_type: Gio.UnixSocketAddressType.ABSTRACT,
        path: GLib.uuid_string_random(),
    });
    const listener = new Gio.SocketListener();
    try {
        listener.add_address(address, Gio.SocketType.STREAM, Gio.SocketProtocol.DEFAULT, null);
        const client = new Gio.SocketClient().connect(address, null);
        const [peer] = listener.accept(null);
        return [client, peer];
    } finally {
        listener.close();
    }
}

const encode = text => new TextEncoder().encode(text);
for (const trial of ['fresh', 'silent', 'partial', 'blocked', 'stale', 'extra', 'fresh']) {
    const [client, peer] = pair();
    try {
        const headers = client.get_output_stream();
        const output = new Gio.DataInputStream({base_stream: client.get_input_stream()});
        if (trial === 'blocked') {
            // Leave no room for the acknowledgement. A queued valid reply
            // must not help if the acknowledgement cannot get through.
            const padding = new Uint8Array(4096);
            try {
                for (;;)
                    headers.write_nonblocking(padding, null);
            } catch (error) {
                if (!error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.WOULD_BLOCK))
                    throw error;
            }
        }
        if (trial !== 'silent') {
            const replies = {partial: '[1,', stale: '[2,"fresh"]\n', extra: '[1,"fresh",999]\n'};
            const reply = replies[trial] ?? '[1,"fresh"]\n';
            peer.get_output_stream().write_all(encode(reply), null);
        }
        const stalled = ['silent', 'partial', 'blocked'].includes(trial);
        const deadline = GLib.get_monotonic_time() + (stalled ? 50000 : 1000000);
        try {
            const fault = await observeTrial(headers, output, 1, deadline);
            if (trial !== 'fresh' || fault !== 'fresh')
                throw new Error('Stalled exchange accepted');
        } catch (error) {
            if (stalled) {
                if (!error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED) ||
                    GLib.get_monotonic_time() < deadline)
                    throw error;
            } else if (trial === 'fresh' || error.message !== 'Unexpected publication sequence or deadline') {
                throw error;
            }
        }
        if (headers.has_pending() || output.has_pending())
            throw new Error('Notice I/O still pending');
        if (trial !== 'blocked') {
            const bytes = peer.get_input_stream().read_bytes(32, null);
            if (new TextDecoder().decode(bytes.get_data()) !== 'observed\n')
                throw new Error('Expected a single acknowledgement');
        }
    } finally {
        client.close(null);
        peer.close(null);
    }
}
print('Notice trial timeout checks passed');
