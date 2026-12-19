// Disconnected prototype. The caller creates one transparent, clipped
// actor per request and cancels the handle before destroying the actor.
import {planShellSurface} from './snapshot.mjs';
import {createReuseGuard} from './withdrawal.mjs';

const used = new WeakSet();

// A disappearing source must not leave the other callbacks installed.
function disconnectAll(hooks) {
    let failure;
    for (const [source, id] of hooks) {
        try {
            source.disconnect(id);
        } catch (error) {
            failure ??= error;
        }
    }
    hooks.length = 0;
    if (failure)
        throw failure;
}

export function prepareSurface(shell, main, sizes, observe, actor, {retired, live} = {}) {
    if (!actor || used.has(actor) || actor.get_opacity() !== 0)
        return null;
    const request = observe();
    const plan = planShellSurface(shell, main, sizes, request, actor);
    if (!plan)
        return null;
    used.add(actor);

    const hooks = [];
    let closed = false, attempted = false, stop;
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
                disconnectAll(hooks);
            } finally {
                if (stop)
                    stop();
                else
                    plan.cancel();
            }
        }
    }

    // A round trip between paints would pass the snapshot comparison.
    // Retire on entry to overview and on any session mode change,
    // including lock. Subscribe before handing out the rectangle.
    try {
        for (const [source, name] of [
            [shell.workspace_manager, 'active-workspace-changed'],
            [main.overview, 'showing'],
            [main.sessionMode, 'updated'],
        ]) {
            const id = source.connect(name, cancel);
            if (!id)
                throw new Error('missing Shell signal');
            hooks.push([source, id]);
        }
    } catch {
        cancel();
        return null;
    }

    function reveal() {
        if (closed || attempted)
            return false;
        attempted = true;
        const arm = createReuseGuard(shell.stage, cancel, live);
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
