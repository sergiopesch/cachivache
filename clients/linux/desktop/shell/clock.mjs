// Absolute deadlines and paint checks must use the same monotonic clock.
import GLib from 'gi://GLib';

export const clock = Object.freeze({
    nowUs: () => GLib.get_monotonic_time(),
    at(deadline, cancel) {
        const source = GLib.timeout_source_new(0);
        source.set_ready_time(deadline);
        source.set_callback(() => {
            cancel();
            return GLib.SOURCE_REMOVE;
        });
        if (!source.attach(null))
            return null;
        return () => source.destroy();
    },
});
