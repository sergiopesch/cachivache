// Disconnected prototype. The caller creates one transparent, clipped
// actor per request and cancels the handle before destroying the actor.
import {planShellSurface} from './snapshot.mjs';
import {createReuseGuard} from './withdrawal.mjs';

const used = new WeakSet();

export function prepareSurface(shell, main, sizes, observe, actor, retired = null) {
    if (!actor || used.has(actor) || actor.get_opacity() !== 0)
        return null;
    const request = observe();
    const plan = planShellSurface(shell, main, sizes, request, actor);
    if (!plan)
        return null;
    used.add(actor);

    const manager = shell.workspace_manager;
    let closed = false, attempted = false, signal, stop;
    function cancel() {
        if (closed)
            return;
        closed = true;
        try {
            mask();
        } finally {
            retired?.();
        }
    }

    function mask() {
        try {
            actor.set_opacity(0);
            actor.hide();
        } finally {
            try {
                if (signal)
                    manager.disconnect(signal);
            } finally {
                if (stop)
                    stop();
                else
                    plan.cancel();
            }
        }
    }

    // A round trip between paints would pass the snapshot comparison.
    // Subscribe before handing the rectangle to the allocating caller.
    try {
        signal = manager.connect('active-workspace-changed', cancel);
    } catch {
        cancel();
        return null;
    }
    if (!signal) {
        cancel();
        return null;
    }

    function reveal() {
        if (closed || attempted)
            return false;
        attempted = true;
        const arm = createReuseGuard(shell.stage, cancel);
        stop = arm(request.context, plan, observe);
        // Observing the current request can itself cause cancellation.
        if (closed || !stop) {
            stop?.();
            return false;
        }
        actor.set_opacity(255);
        return !closed;
    }
    return Object.freeze({rect: plan.rect, cancel, reveal});
}
