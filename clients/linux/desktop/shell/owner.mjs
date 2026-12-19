// Offline prototype. The caller authenticates the app independently and
// supplies a local proxy for its well-known name. Never follow a new owner.
import {prepareSurface} from './surface.mjs';
import {APP_ID} from './target.mjs';

export function createSurfaceSession(shell, main, proxy, sender) {
    let disabled = false, preparing = false, current = null, signal;
    function disable() {
        if (disabled)
            return;
        disabled = true;
        try {
            current?.cancel();
        } finally {
            if (signal)
                proxy.disconnect(signal);
        }
    }

    // Watch before checking the cached owner. No bus query on a paint.
    try {
        signal = proxy.connect('notify::g-name-owner', disable);
        if (!signal || typeof sender !== 'string' || !/^:[0-9]+\.[0-9]+$/.test(sender) ||
            proxy.get_name() !== APP_ID || proxy.get_name_owner() !== sender)
            disable();
    } catch {
        disable();
    }
    if (disabled)
        return null;

    function prepare(sizes, observe, actor) {
        if (disabled || preparing || current)
            return null;
        // An observation may synchronously cause disable or another request.
        function read() {
            const request = observe();
            return disabled ? null : request;
        }
        preparing = true;
        try {
            const handle = prepareSurface(shell, main, sizes, read, actor, () => {
                current = null;
            });
            if (disabled) {
                handle?.cancel();
                return null;
            }
            current = handle;
            return handle;
        } finally {
            preparing = false;
        }
    }
    return Object.freeze({prepare, disable});
}
