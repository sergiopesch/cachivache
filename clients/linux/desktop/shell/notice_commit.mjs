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
