// Read the private writer's metadata before consulting any test controls.
export function parseNoticePublication(line, kind, nowUs) {
    const fields = JSON.parse(line);
    if (!Array.isArray(fields) || fields.length !== 4)
        throw new Error('Invalid notice publication');
    const [card, name, ack, deadlineUs] = fields;
    if (name !== kind || typeof card !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(card) ||
        typeof ack !== 'string' || !/^[0-9a-f]{16}$/.test(ack) ||
        !Number.isSafeInteger(nowUs) || nowUs < 0 ||
        !Number.isSafeInteger(deadlineUs) || deadlineUs <= nowUs)
        throw new Error('Invalid or expired notice publication');
    return {deadlineUs, matches: (id, reply) => id === card && reply === ack};
}

// Offline only. Record the decision on the compositor's main loop.
// Never send a reusable approval back to the client.
export function createNoticeCommit(id, deadlineUs, watch, current, now, record) {
    let spent = false;
    return number => {
        if (spent || number !== id)
            return;
        // Spend even on failure or re-entry. A new view needs a new plan.
        spent = true;
        if (!Number.isSafeInteger(id) || id <= 0 || id > 0xffffffff ||
            !Number.isSafeInteger(deadlineUs))
            return;
        try {
            if (current() !== true || watch.valid() !== true || watch.withdrawn !== false)
                return;
            const time = now();
            if (!Number.isSafeInteger(time) || time < 0 || time >= deadlineUs)
                return;
        } catch {
            // No evidence if the actor or its binding disappeared.
            return;
        }
        // This synchronous record is the end of the experiment. No await,
        // queued callback or transport between the check and the record.
        record(id);
    };
}

// One outstanding descriptor. A compositor paint can run before the
// socket callback. Keep the very first watch, even if already refused.
export function queueNotice(stage, readable, arm) {
    let signal, watch, failed = false;
    function detach() {
        if (signal) {
            stage.disconnect(signal);
            signal = null;
        }
    }
    function sample() {
        if (!signal)
            return;
        try {
            if (!readable())
                return;
            detach();
            watch = arm();
        } catch {
            failed = true;
            detach();
        }
    }
    signal = stage.connect('before-paint', sample);
    return {
        take() {
            sample();
            detach();
            if (failed || !watch)
                throw new Error('Missing publication watch');
            const original = watch;
            watch = null;
            return original;
        },
        stop() {
            detach();
            watch?.stop?.();
            watch = null;
        },
    };
}
