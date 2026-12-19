// Offline prototype. The launcher supplies its own Gio.Subprocess and
// a candidate unique sender. The bus must tie it to that live child.
import {prepareSurface} from './surface.mjs';
import {APP_ID} from './target.mjs';

// A helper can be disabled and rebound to the same running app. Keep
// one high-water mark for the lifetime of the launcher's child handle.
const lastReveal = new WeakMap();

export function createSurfaceSession(shell, main, proxy, sender, child, lookupPid) {
    let disabled = false, preparing = false, current = null, signal;
    let verified = false, identifier, connection;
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

    // This check also runs before paint. Both getters are local.
    function currentLaunch() {
        if (disabled)
            return false;
        try {
            if (child.get_identifier() === identifier && proxy.get_name_owner() === sender)
                return true;
        } catch {
            // An unreadable child or proxy ends the session.
        }
        disable();
        return false;
    }

    async function verify() {
        try {
            identifier = child.get_identifier();
            if (typeof identifier === 'string' && /^[1-9][0-9]*$/.test(identifier)) {
                connection = proxy.get_connection();
                const pid = await lookupPid(connection, sender);
                if (Number.isSafeInteger(pid) && String(pid) === identifier && currentLaunch()) {
                    verified = true;
                    return true;
                }
            }
        } catch {
            // Missing credentials or a failed bus query cannot grant access.
        }
        disable();
        return false;
    }

    // The trusted adapter takes connection and sender from the bus
    // callback. Only the per-launch uint32 sequence comes from the app.
    function prepare(message, sizes, observe, actor) {
        if (!verified || !currentLaunch() || !connection ||
            message?.connection !== connection || message.sender !== sender)
            return null;
        const sequence = message.sequence;
        if (!Number.isInteger(sequence) || sequence > 0xffffffff ||
            sequence <= (lastReveal.get(child) ?? 0))
            return null;
        // Consume before any callback, even if busy or no layout fits.
        lastReveal.set(child, sequence);
        if (preparing || current)
            return null;
        // An observation may synchronously cause disable or another request.
        function read() {
            if (!currentLaunch())
                return null;
            const request = observe();
            return currentLaunch() ? request : null;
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
    return Object.freeze({ready: verify(), prepare, disable});
}
