// Shell-local comparison only. The caller must independently authenticate
// the app, resolve the sender's credentials and track ownership changes.
export const APP_ID = 'io.github.sergiopesch.Cachivache';
const APP_PATH = '/' + APP_ID.replaceAll('.', '/');

export function matchesResultsWindow(Meta, window, peer) {
    try {
        // sender is the unique bus name on the request. owner and pid come
        // from the bus, never from GTK metadata or the request payload.
        const {sender, owner, pid, statusId} = peer;
        if (typeof sender !== 'string' || !/^:[0-9]+\.[0-9]+$/.test(sender) ||
            sender !== owner || !Number.isSafeInteger(pid) || pid <= 0 ||
            !Number.isInteger(statusId) || statusId <= 0 || statusId > 0xffffffff)
            return false;

        // X11 client properties cannot establish process identity. The
        // hidden renderer and the shared status view can have the same
        // process, bus connection and app ID. Require the exact GTK path.
        const wayland = Meta.WindowClientType.WAYLAND;
        const normal = Meta.WindowType.NORMAL;
        return Number.isInteger(wayland) && Number.isInteger(normal) &&
            window.get_client_type() === wayland && window.get_pid() === pid &&
            window.get_window_type() === normal && window.get_transient_for() === null &&
            window.get_gtk_unique_bus_name() === sender &&
            window.get_gtk_application_id() === APP_ID &&
            window.get_gtk_application_object_path() === APP_PATH &&
            window.get_gtk_window_object_path() === APP_PATH + '/window/' + statusId;
    } catch {
        // A destroyed window or unavailable API is never a match.
        return false;
    }
}
