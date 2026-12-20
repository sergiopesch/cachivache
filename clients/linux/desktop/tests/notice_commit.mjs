// No Shell or display needed.
import {createNoticeCommit} from '../shell/notice_commit.mjs';

function check(ok, reason) {
    if (!ok)
        throw new Error(reason);
}

function missing() {
    throw new Error('view lost');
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
console.log('Final notice checks passed');
