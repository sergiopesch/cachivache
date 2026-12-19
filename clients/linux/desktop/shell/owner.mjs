// Offline prototype. The launcher supplies its own Gio.Subprocess and
// the unique sender from its private pipe. Never accept a PID from IPC.
import {prepareSurface} from './surface.mjs';
import {APP_ID} from './target.mjs';

export function createSurfaceSession(shell, main, proxy, sender, child, lookupPid) {
    let disabled = false, preparing = false, current = null, signal;
    let verified = false, identifier;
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
                const pid = await lookupPid(proxy.get_connection(), sender);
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

    function prepare(sizes, observe, actor) {
        if (!verified || preparing || current || !currentLaunch())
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
