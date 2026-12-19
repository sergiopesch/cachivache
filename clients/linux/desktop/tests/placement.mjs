// Run with node or gjs -m. No display, Shell session or bus required.
import {planPlacement} from '../shell/placement.mjs';

const box = (x, y, width, height) => ({x, y, width, height});
const large = {width: 960, height: 600};
const narrow = {width: 375, height: 700};
const sizes = [large, narrow];
const area = box(0, 32, 1366, 736);
const scene = {available: true, context: {}, area, windows: []};
const empty = box(406, 32, 960, 600);
const right = box(991, 32, 375, 700);
const editor = box(0, 32, 983, 736);
const partial = {...scene, windows: [editor]};

function check(condition, message) {
    if (!condition)
        throw new Error(message);
}

function expect(actual, expected) {
    check(JSON.stringify(actual?.rect ?? null) === JSON.stringify(expected),
        'Expected ' + JSON.stringify(expected) + ', got ' + JSON.stringify(actual?.rect));
}

expect(planPlacement(scene, sizes), empty);
expect(planPlacement(partial, sizes), right);
expect(planPlacement(scene, sizes, right), right);
expect(planPlacement(partial, sizes, empty), right);
const reuse = {reuseOnly: true};
expect(planPlacement(scene, sizes, null, reuse), null);
expect(planPlacement(partial, sizes, empty, reuse), null);
expect(planPlacement(partial, sizes, right, reuse), right);
expect(planPlacement({...scene, area: box(-1280, 32, 1280, 640)}, sizes), box(-960, 32, 960, 600));
expect(planPlacement({...scene, windows: [{...editor, width: 983.01}]}, sizes), null);
expect(planPlacement({...scene, windows: [box(-12, 24, 1378, 744)]}, sizes), null);
expect(planPlacement({...scene, area: box(0, 0, 880, 650)}, sizes), null);

const invalid = [
    null, {}, {...scene, available: false}, {...scene, context: null},
    {...scene, area: box(0, 0.5, 1000, 800)}, {...scene, windows: null},
    ...[[null], [box(0, NaN, 1, 2)], [box(0, 3, 0, 4)], [box(0, 0, Infinity, 1)],
        Array(1), Array(129).fill(editor)].map(windows => ({...scene, windows})),
];
for (const bad of invalid)
    expect(planPlacement(bad, sizes), null);
for (const bad of [[], null, [large, narrow, narrow], [large, null], [{width: 0, height: 1}]])
    expect(planPlacement(scene, bad), null);

for (const change of [...invalid, {...scene, context: {}}, {...scene, windows: [editor]},
    {...scene, area: box(0, 36, 1366, 732)}]) {
    const plan = planPlacement(scene, sizes);
    check(plan.revalidate(scene, empty), 'initial fit');
    check(!plan.revalidate(change, empty), 'unsafe placement survived');
    check(!plan.revalidate(scene, empty), 'withdrawn placement revived');
}
const moved = planPlacement(scene, sizes);
check(!moved.revalidate(scene, {...empty, x: 405}), 'unexpected move');
check(!moved.revalidate(scene, empty), 'moved placement revived');
const cancelled = planPlacement(scene, sizes);
cancelled.cancel();
check(!cancelled.revalidate(scene, empty), 'cancelled placement revived');

// Independent oracle: try every pixel, with the 8 px gap on each side.
function exhaustive({area: a, windows}, choices) {
    for (const {width: w, height: h} of choices) {
        for (let y = a.y; y <= a.y + a.height - h; y++) {
            for (let x = a.x + a.width - w; x >= a.x; x--) {
                if (windows.every(b => x + w + 8 <= b.x || y + h + 8 <= b.y ||
                    b.x + b.width + 8 <= x || b.y + b.height + 8 <= y))
                    return box(x, y, w, h);
            }
        }
    }
    return null;
}

let seed = 709;
function random(max) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return Math.floor(seed / 2 ** 32 * max);
}
const choices = [{width: 21, height: 11}, {width: 9, height: 16}];
for (let i = 0; i < 1000; i++) {
    const windows = Array.from({length: random(10)}, () =>
        box(random(128) / 2 - 32, random(96) / 2 - 8, random(16) + 1, random(14) + 1));
    const sample = {...scene, area: box(-19, 2, 40, 32), windows};
    expect(planPlacement(sample, choices), exhaustive(sample, choices));
}
console.log('Placement, withdrawal and 1,000 exhaustive comparisons passed.');
