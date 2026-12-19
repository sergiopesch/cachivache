// Offline Shell prototype. The caller owns the surface and must suppress
// it synchronously on withdrawal. No window operation belongs here.
// Create once per verified view. Only a fresh, authorized request may
// replace its guard. A delayed stop belongs to that particular binding.
export function createReuseGuard(stage, withdraw, live = () => true) {
    const owner = {stage, withdraw, live, stop: null};
    return (request, plan, observe) => watchReuse(owner, request, plan, observe);
}

function watchReuse(owner, request, plan, observe) {
    const {stage, withdraw} = owner;
    let active = true;
    let signal = null;
    function stop() {
        if (!active)
            return;
        active = false;
        try {
            plan.cancel();
        } finally {
            try {
                if (signal !== null)
                    stage.disconnect(signal);
            } finally {
                // Teardown itself may have synchronously installed a successor.
                if (owner.stop === stop) {
                    owner.stop = null;
                    withdraw(request);
                }
            }
        }
    }

    function beforePaint() {
        if (!active)
            return;
        let valid = false;
        try {
            const state = observe();
            valid = state?.context === request && plan.revalidate(state) && owner.live();
        } catch {
            // A lost peer or an unreadable actor invalidates the request.
        }
        if (!valid)
            stop();
    }

    // Transfer ownership before retiring the previous hook. Its cleanup
    // must not mask the same actor now owned by a different request.
    const previous = owner.stop;
    owner.stop = stop;
    try {
        previous?.();
        if (!active)
            return null;
        signal = stage.connect('before-paint', beforePaint);
    } catch {
        stop();
        return null;
    }
    if (!signal) {
        signal = null;
        stop();
        return null;
    }
    beforePaint();
    return active ? stop : null;
}
