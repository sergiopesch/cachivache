// No Shell or display needed.
import {createNoticeCommit, parseNoticePublication, queueNotice} from '../shell/notice_commit.mjs';

function check(ok, reason) {
    if (!ok)
        throw new Error(reason);
}

function missing() {
    throw new Error('view lost');
}

for (const kind of ['camera', 'tryon']) {
    const ack = '0123456789abcdef';
    const identity = ['c_1', kind, ack];
    const line = JSON.stringify([...identity, 100]);
    const notice = parseNoticePublication(line, kind, 99);
    check(notice.deadlineUs === 100 && notice.matches('c_1', ack), 'lost publication');
    check(!notice.matches('c_2', ack) && !notice.matches('c_1', 'fedcba9876543210'), 'wrong publication');
    const records = [];
    const commit = createNoticeCommit(1, notice.deadlineUs, {valid: () => true, withdrawn: false},
        () => true, () => 100, id => records.push(id));
    commit(1);
    check(!records.length, 'accepted a reply at the writer cutoff');

    for (const bad of [null, '{', JSON.stringify(identity), JSON.stringify([...identity, 100, 101]),
        JSON.stringify(['c_1', 'other', ack, 100]), JSON.stringify(['c_1', kind, '', 100]),
        ...[null, 98, 99, 99.5, '100', 2 ** 53].map(value => JSON.stringify([...identity, value]))]) {
        let refused = false;
        try {
            parseNoticePublication(bad, kind, 99);
        } catch {
            refused = true;
        }
        check(refused, 'malformed or expired publication accepted');
    }
}

for (const change of [
    {current: () => false}, {current: missing}, {current: () => Promise.resolve(true)},
    {valid: () => false}, {valid: missing}, {valid: () => undefined},
    {withdrawn: true}, {withdrawn: undefined},
    {now: () => 100}, {now: () => 101}, {now: () => NaN}, {now: missing},
]) {
    const clear = {current: () => true, valid: () => true, withdrawn: false, now: () => 99};
    const state = {...clear, ...change};
    const records = [];
    const commit = createNoticeCommit(1, 100, state, () => state.current(),
        () => state.now(), id => records.push(id));
    commit(1);
    Object.assign(state, clear);
    commit(1);
    check(!records.length, 'refused notice revived');
}

const watch = {valid: () => true, withdrawn: false};
for (const [id, deadline] of [[0, 100], [2 ** 32, 100], ['1', 100], [1, Infinity], [1, '100']]) {
    const commit = createNoticeCommit(id, deadline, watch, () => true, () => 99, missing);
    commit(id);
}

const records = [];
const commit = createNoticeCommit(2, 100, watch, () => true, () => 99, id => {
    records.push(id);
    commit(id);
});
commit(1);
commit('2');
check(!records.length, 'stale number confirmed a replacement');
commit(2);
check(records.length === 1 && records[0] === 2, 'missing or reentrant record');
commit(2);
check(records.length === 1, 'duplicate record');
// The first paint with data queued and the normal socket dispatch
// must share one watch, including a refusal or a failed observation.
for (const trial of ['dispatch', 'paint', 'refused', 'error', 'teardown']) {
    let callback, connected = false, ready = false, visible = true, arms = 0, stops = 0;
    const stage = {
        connect(name, fn) {
            check(name === 'before-paint', 'late observation');
            callback = fn;
            connected = true;
            return 1;
        },
        disconnect(id) {
            check(id === 1 && connected, 'invalid disconnect');
            connected = false;
        },
    };
    const queued = queueNotice(stage, () => {
        if (ready && trial === 'error')
            throw new Error('socket lost');
        return ready;
    }, () => {
        arms++;
        return {eligible: visible, stop() { stops++; }};
    });
    callback();
    check(!arms && connected, 'idle paint armed a watch');
    ready = true;
    visible = trial !== 'refused';
    if (trial !== 'dispatch')
        callback();
    visible = true;
    if (trial === 'teardown')
        queued.stop();
    let original;
    try {
        original = queued.take();
    } catch (e) {
        check(e.message === 'Missing publication watch', 'unexpected queue failure');
    }
    check(!connected, 'paint listener leaked');
    callback(); // a stale paint cannot create a replacement
    queued.stop();
    check(arms === (trial === 'error' ? 0 : 1), 'unexpected watch count');
    check(stops === (trial === 'teardown' ? 1 : 0), 'wrong watch owner');
    if (trial === 'error' || trial === 'teardown')
        check(!original, 'lost watch revived');
    else
        check(original?.eligible === (trial !== 'refused'), 'first paint decision lost');
}
console.log('Final notice and queued publication checks passed');
