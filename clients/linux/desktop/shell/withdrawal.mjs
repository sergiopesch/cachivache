// Offline Shell prototype. The caller owns the surface and must suppress
// it synchronously on withdrawal. No window operation belongs here.
export function watchReuse(stage, plan, observe, withdraw) {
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
                withdraw();
            }
        }
    }

    function beforePaint() {
        if (!active)
            return;
        let valid = false;
        try {
            valid = plan.revalidate(observe());
        } catch {
            // A lost peer or an unreadable actor invalidates the request.
        }
        if (!valid)
            stop();
    }

    try {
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
