// Offline prototype. The launcher supplies its own Gio.Subprocess and
// a candidate unique sender. The bus must tie it to that live child.
import {prepareSurface} from './surface.mjs';
import {APP_ID} from './target.mjs';

// A helper can be disabled and rebound to the same running app. Keep
// one high-water mark for the lifetime of the launcher's child handle.
const spent = new WeakMap();

export function createSurfaceSession(shell, main, proxy, sender, child, lookupPid, clock, newRevealPath, onDisable) {
    let revealPath = null;
    let disabled = false, preparing = false, current = null, signal;
    let cancelledThrough = 0;
    let verified = false, identifier, connection;
    function disable() {
        if (disabled)
            return;
        disabled = true;
        revealPath = null;
        try {
            // The unique sender can outlive its well-known name.
            // Detach the receiver on every invalidation, even if the
            // extension itself remains enabled.
            onDisable?.();
        } finally {
            try {
                current?.cancel();
            } finally {
                if (signal)
                    proxy.disconnect(signal);
            }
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

    // Before each paint, use only local state.
    function currentLaunch() {
        if (disabled)
            return false;
        try {
            if (!connection.is_closed() && child.get_identifier() === identifier &&
                proxy.get_name_owner() === sender)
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
                    // A sequence still in transit is absent from spent.
                    // Give this receiver its own address even when the
                    // child, unique name and bus connection all survive.
                    const path = newRevealPath();
                    if (typeof path !== 'string' || !/^(\/[a-zA-Z0-9_]+)+$/.test(path) || disabled) {
                        disable();
                        return false;
                    }
                    revealPath = path;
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

    // Connection, sender and reveal path are bus callback metadata.
    // Only the per-launch uint32 sequence is in the signal body.
    function authenticatedSequence(message) {
        if (!verified || !currentLaunch() ||
            message?.connection !== connection || message.sender !== sender)
            return null;
        const sequence = message.sequence;
        return Number.isInteger(sequence) && sequence > 0 && sequence <= 0xffffffff ? sequence : null;
    }

    // On Stop or mask the app gives the last sequence issued, including
    // work still in transit. An older cancellation cannot hide a successor.
    function cancelThrough(message) {
        const sequence = authenticatedSequence(message);
        if (sequence === null)
            return;
        cancelledThrough = Math.max(cancelledThrough, sequence);
        spent.set(child, Math.max(spent.get(child) ?? 0, sequence));
        if (current && current.sequence <= sequence)
            current.cancel();
    }

    function prepare(message, sizes, observe, actor) {
        const sequence = authenticatedSequence(message);
        if (sequence === null || message.path !== revealPath || sequence <= (spent.get(child) ?? 0))
            return null;
        // Consume before any callback, even if busy or no layout fits.
        spent.set(child, sequence);
        if (preparing || current)
            return null;
        // Only the trusted local result can supply the deadline. Pin
        // it on first observation. The surface pins the context object.
        let deadline, disarm;
        function live() {
            if (sequence <= cancelledThrough || !currentLaunch())
                return false;
            if (deadline === undefined)
                return true;
            try {
                const now = clock.nowUs();
                return Number.isSafeInteger(now) && now >= 0 && now < deadline;
            } catch {
                return false;
            }
        }
        function read() {
            if (!live())
                return null;
            let result;
            try {
                result = observe();
            } catch {
                return null;
            }
            if (result?.sequence !== sequence || !result.context ||
                typeof result.context !== 'object' || !Number.isSafeInteger(result.expiresAtUs))
                return null;
            deadline ??= result.expiresAtUs;
            return result.expiresAtUs === deadline && live() ? result : null;
        }
        preparing = true;
        try {
            const handle = prepareSurface(shell, main, sizes, read, actor, {
                live,
                retired() {
                    current = null;
                    disarm?.();
                },
            });
            if (!handle)
                return null;
            // A static desktop may have no next paint. Cancel even a
            // transparent allocation, freeing the slot for a fresh result.
            try {
                disarm = clock.at(deadline, handle.cancel);
            } catch {
                handle.cancel();
                return null;
            }
            if (!disarm || !live()) {
                handle.cancel();
                return null;
            }
            current = {sequence, cancel: handle.cancel};
            return handle;
        } finally {
            preparing = false;
        }
    }
    return Object.freeze({
        ready: verify(),
        get revealPath() { return revealPath; },
        prepare, cancelThrough, disable,
    });
}
