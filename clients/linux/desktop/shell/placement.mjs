// ADR 0005. Shell-local geometry only. No window operations or IPC.
const GAP = 8;
export const MAX_WINDOWS = 128; // Bound work on the compositor thread. Never truncate.
const coord = n => Number.isFinite(n) && Math.abs(n) <= 2 ** 30;
const dimension = n => Number.isInteger(n) && n > 0 && coord(n);
const size = r => dimension(r?.width) && dimension(r.height);
const exact = r => size(r) && Number.isInteger(r.x) && coord(r.x) &&
    Number.isInteger(r.y) && coord(r.y);

function padded(r) {
    if (!coord(r?.x) || !coord(r.y) || !coord(r.width) || !coord(r.height) ||
        r.width <= 0 || r.height <= 0)
        return null;
    return {
        left: Math.floor(r.x) - GAP, top: Math.floor(r.y) - GAP,
        right: Math.ceil(r.x + r.width) + GAP, bottom: Math.ceil(r.y + r.height) + GAP,
    };
}

function exclusions(scene) {
    if (scene?.available !== true || !scene.context || !exact(scene.area) ||
        !Array.isArray(scene.windows) || scene.windows.length > MAX_WINDOWS)
        return null;
    const blocks = [];
    for (const window of scene.windows) {
        const block = padded(window);
        if (!block)
            return null;
        blocks.push(block);
    }
    return blocks;
}

function fits(area, blocks, r) {
    return r.x >= area.x && r.y >= area.y &&
        r.x + r.width <= area.x + area.width && r.y + r.height <= area.y + area.height &&
        blocks.every(b => r.x >= b.right || r.x + r.width <= b.left ||
            r.y >= b.bottom || r.y + r.height <= b.top);
}

function choose(area, blocks, sizes, current, reuseOnly) {
    if (current && sizes.some(s => s.width === current.width && s.height === current.height) &&
        fits(area, blocks, current))
        return current;
    if (reuseOnly)
        return null;

    // A highest fit touches the work area top or a padded bottom. At each
    // height sweep left, visiting each blocker just once in right-edge order.
    const rows = new Set([area.y]);
    for (const b of blocks) {
        if (b.bottom > area.y)
            rows.add(b.bottom);
    }
    const heights = [...rows].sort((a, b) => a - b);
    blocks.sort((a, b) => b.right - a.right);
    for (const {width, height} of sizes) {
        for (const y of heights) {
            if (y + height > area.y + area.height)
                break;
            let x = area.x + area.width - width;
            for (const b of blocks) {
                if (b.right <= x)
                    break;
                if (b.left < x + width && b.top < y + height && b.bottom > y)
                    x = b.left - width;
            }
            if (x >= area.x)
                return {x, y, width, height};
        }
    }
    return null;
}

// One request, one position. Retain only the target and an opaque context
// token, never the window list. A failed check withdraws the result forever.
function placement(context, {x, y, width, height}) {
    const rect = Object.freeze({x, y, width, height});
    let active = true;
    return Object.freeze({
        rect,
        cancel() { active = false; },
        revalidate(scene, actual) {
            const blocks = active && scene?.context === context && exclusions(scene);
            active = Boolean(blocks && actual?.x === x && actual.y === y &&
                actual.width === width && actual.height === height && fits(scene.area, blocks, rect));
            return active;
        },
    });
}

export function planPlacement(scene, sizes, current = null, {reuseOnly = false} = {}) {
    const blocks = exclusions(scene);
    if (!blocks || !Array.isArray(sizes) || sizes.length < 1 || sizes.length > 2 ||
        !size(sizes[0]) || (sizes.length === 2 && !size(sizes[1])) ||
        (current !== null && !exact(current)))
        return null;
    const box = choose(scene.area, blocks, sizes, current, reuseOnly);
    return box && placement(scene.context, box);
}
