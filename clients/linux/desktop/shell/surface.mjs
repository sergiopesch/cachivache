// Disconnected prototype. The caller creates one transparent, clipped
// St.Label per request and cancels the handle before destroying the actor.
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

function hideLabel(actor) {
    try {
        actor.set_opacity(0);
        actor.hide();
    } finally {
        // Detaching alone leaves the original ATK text object readable.
        try {
            actor.text = '';
        } finally {
            actor.get_parent()?.remove_child(actor);
        }
    }
}

export function prepareSurface(shell, main, sizes, observe, actor, {retired, live = () => true} = {}) {
    if (!actor || used.has(actor) || actor.get_opacity() !== 0 ||
        actor.get_parent() !== null || typeof actor.text !== 'string' || actor.accessible_name)
        return null;
    const request = observe();
    const plan = planShellSurface(shell, main, sizes, request, actor);
    if (!plan)
        return null;
    used.add(actor);

    // Opacity does not hide text from ATK. Allocate an empty label at
    // the fixed outer size and populate it only after the guard passes.
    let text = actor.text;
    actor.text = '';

    const hooks = [];
    let closed = false, attempted = false, stop;
    function cancel() {
        if (closed)
            return;
        closed = true;
        text = '';
        try {
            mask();
        } finally {
            retired?.();
        }
    }

    function mask() {
        try {
            hideLabel(actor);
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

    // Give the next layout pass to the text. Clutter notifications can
    // cancel synchronously, even before the label has a parent.
    let layout = 'new';
    function pending() {
        return !closed && live() && actor.get_opacity() === 0 && actor.text === '' &&
            !actor.accessible_name && actor.reactive === false && actor.can_focus === false &&
            actor.clip_to_allocation === true;
    }

    function allocate() {
        if (closed || attempted || layout !== 'new')
            return false;
        layout = 'allocating';
        const {x, y, width, height} = plan.rect;
        try {
            if (!pending() || actor.get_parent() !== null)
                return false;
            actor.set_position(x, y);
            if (closed)
                return false;
            actor.set_size(width, height);
            if (!pending())
                return false;
            main.uiGroup.add_child(actor);
            if (closed)
                return false;
            // Let Clutter process the queued layout. Allocating by hand
            // can leave another pass queued for an already detached label
            // if notify::allocation cancels this request.
            const box = actor.get_allocation_box();
            if (!pending() || actor.get_parent() !== main.uiGroup || !actor.has_allocation() ||
                box.x1 !== x || box.y1 !== y || box.x2 !== x + width || box.y2 !== y + height)
                return false;
            layout = 'allocated';
            return true;
        } catch {
            return false;
        } finally {
            if (layout !== 'allocated')
                cancel();
        }
    }

    function reveal() {
        if (closed || attempted || layout === 'allocating')
            return false;
        attempted = true;
        const arm = createReuseGuard(shell.stage, cancel, live);
        stop = arm(request.context, plan, observe);
        // Observing the current request can itself cause cancellation.
        if (closed || !stop) {
            stop?.();
            return false;
        }
        try {
            actor.text = text;
            // A text notification can synchronously retire this label.
            if (closed)
                return false;
            actor.set_opacity(255);
            return !closed;
        } catch {
            cancel();
            return false;
        }
    }
    return Object.freeze({rect: plan.rect, allocate, cancel, reveal});
}
