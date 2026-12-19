// Read only inside Shell. The caller supplies global, Main and a fresh,
// trusted observation for this request. No window identifier crosses IPC.
import {MAX_WINDOWS, planPlacement} from './placement.mjs';

function valid(r) {
    return Number.isFinite(r?.x) && Number.isFinite(r.y) &&
        Number.isFinite(r.width) && r.width > 0 &&
        Number.isFinite(r.height) && r.height > 0;
}

// Cover both the decorated frame and the buffer (including client shadows).
// Also cover the transformed actor, which may extend past either rectangle.
// The caller must decline effects whose paint escapes these bounds.
function outer(window, actor) {
    const frame = window.get_frame_rect();
    const buffer = window.get_buffer_rect();
    const [x, y] = actor.get_transformed_position();
    const [width, height] = actor.get_transformed_size();
    if (!valid(frame) || !valid(buffer) || !valid({x, y, width, height}))
        return null;
    const left = Math.floor(Math.min(frame.x, buffer.x, x));
    const top = Math.floor(Math.min(frame.y, buffer.y, y));
    const right = Math.ceil(Math.max(frame.x + frame.width, buffer.x + buffer.width, x + width));
    const bottom = Math.ceil(Math.max(frame.y + frame.height, buffer.y + buffer.height, y + height));
    return {x: left, y: top, width: right - left, height: bottom - top};
}

function expected(window, workspace) {
    // Ignore only windows known to be absent. An incomplete visibility
    // answer must not silently remove a blocker.
    return window.located_on_workspace(workspace) !== false && window.minimized !== true &&
        window.showing_on_its_workspace() !== false;
}

function read(shell, main, request, reuse) {
    if (request?.stable !== true || !request.context ||
        main.sessionMode.isLocked !== false || main.sessionMode.isGreeter !== false ||
        main.overview.visible !== false || main.overview.visibleTarget !== false)
        return null;

    const display = shell.display;
    const workspace = shell.workspace_manager.get_active_workspace();
    let index = request.monitor;
    if (index === undefined) {
        const focus = display.focus_window;
        index = focus === null ? main.layoutManager.primaryIndex : focus.get_monitor();
    }
    if (!Number.isInteger(index) || index < 0)
        return null;
    const monitor = main.layoutManager.monitors[index];
    if (!monitor || display.get_monitor_in_fullscreen(index) !== false)
        return null;
    const scale = display.get_monitor_scale(index);
    if (!Number.isFinite(scale) || scale <= 0)
        return null;
    const {x, y, width, height} = workspace.get_work_area_for_monitor(index);
    const area = {x, y, width, height};

    // The workspace catches missing actors. The actor list catches visible
    // transients and windows crossing into this monitor from another one.
    const listed = workspace.list_windows();
    const actors = shell.get_window_actors();
    // Bound both passes, including entries that may turn out to be hidden.
    const limit = MAX_WINDOWS + (request.verifiedTarget ? 1 : 0);
    if (!Array.isArray(listed) || !Array.isArray(actors) ||
        listed.length > limit || actors.length > limit)
        return null;
    const pending = new Set(listed.filter(w => expected(w, workspace)));
    const windows = [];
    let current = null;
    for (const actor of actors) {
        const w = actor.get_meta_window();
        const mapped = actor.is_mapped();
        if (!w || typeof mapped !== 'boolean')
            return null;
        const target = w === request.verifiedTarget;
        if (!mapped && !target) {
            if (expected(w, workspace))
                return null;
            continue;
        }
        pending.delete(w);
        const bounds = outer(w, actor);
        if (!bounds)
            return null;
        if (target) {
            // A pre-map measurement is useful for placement, but never
            // sufficient to switch an existing view in place.
            if (reuse && (!mapped || actor.get_paint_opacity() !== 255))
                return null;
            if (current || w.minimized !== false || w.located_on_workspace(workspace) !== true ||
                w.showing_on_its_workspace() !== true || w.get_monitor() !== index)
                return null;
            current = bounds;
        } else {
            windows.push(bounds);
        }
    }
    if (pending.size || (request.verifiedTarget && !current))
        return null;
    return {workspace, index, monitor, scale, current,
        scene: {available: true, area, windows, context: request.context}};
}

// Losing a compositor object during a read makes the whole snapshot unusable.
function snapshot(shell, main, request, reuse) {
    try {
        return read(shell, main, request, reuse);
    } catch {
        return null;
    }
}

export function planForShell(shell, main, sizes, request) {
    return planView(shell, main, sizes, request, false);
}

// No new toplevel, no relocation. Only the existing, verified surface
// at its current outer size and position may be considered for reuse.
export function planReuse(shell, main, sizes, request) {
    if (!request?.verifiedTarget)
        return null;
    return planView(shell, main, sizes, request, true);
}

// A local, non-interactive Shell actor is outside the Meta.Window
// list. Every window remains a blocker, including the app's own.
export function planShellSurface(shell, main, sizes, request, surface) {
    if (!surface || request?.verifiedTarget)
        return null;
    return planView(shell, main, sizes, request, false, surface);
}

function surfaceBounds(surface) {
    try {
        if (surface.is_mapped() !== true || surface.has_allocation() !== true ||
            surface.reactive !== false || surface.can_focus !== false ||
            surface.clip_to_allocation !== true)
            return null;
        const [x, y] = surface.get_transformed_position();
        const [width, height] = surface.get_transformed_size();
        return {x, y, width, height};
    } catch {
        return null;
    }
}

function planView(shell, main, sizes, request, reuse, surface = null) {
    const start = snapshot(shell, main, request, reuse);
    if (!start)
        return null;
    const plan = planPlacement(start.scene, sizes, start.current, {reuseOnly: reuse});
    if (!plan)
        return null;
    return guard(shell, main, plan, start, request.verifiedTarget, reuse, surface);
}

// Keep the full snapshot out of the closure. Stop reading the desktop after
// cancellation, including callbacks queued before Stop or disconnection.
function guard(shell, main, plan, {workspace, index, monitor, scale, scene: {context}}, target, reuse, surface) {
    let active = true;
    function cancel() {
        active = false;
        target = null;
        surface = null;
        plan.cancel();
        return false;
    }
    return Object.freeze({
        rect: plan.rect,
        cancel,
        revalidate(next) {
            if (!active || next?.context !== context)
                return cancel();
            if (surface) {
                if (next.verifiedTarget)
                    return cancel();
            } else if (!next.verifiedTarget || (target && target !== next.verifiedTarget)) {
                return cancel();
            }
            const now = snapshot(shell, main, next, reuse);
            if (!now || now.workspace !== workspace || now.index !== index ||
                now.monitor !== monitor || now.scale !== scale ||
                !plan.revalidate(now.scene, surface ? surfaceBounds(surface) : now.current))
                return cancel();
            target = next.verifiedTarget;
            return true;
        },
    });
}
