// Synthetic Meta.Window and Clutter.Actor objects only.
import {createSurfaceSession} from '../shell/owner.mjs';
import {APP_ID} from '../shell/target.mjs';
import {prepareSurface} from '../shell/surface.mjs';
import {createReuseGuard} from '../shell/withdrawal.mjs';
import {planForShell, planReuse, planShellSurface} from '../shell/snapshot.mjs';

function check(ok, reason) {
    if (!ok)
        throw new Error(reason);
}

const sizes = [{width: 40, height: 40}];
const box = (x, y, width, height) => ({x, y, width, height});
const areas = [box(0, 24, 100, 60), box(-100, 0, 100, 100)];
const monitors = [{}, {}];
const main = {
    layoutManager: {primaryIndex: 0, monitors},
    overview: {visible: false, visibleTarget: false},
    sessionMode: {isLocked: false, isGreeter: false},
};
const display = {
    focus_window: null, scale: 1.25, fullscreen: false,
    get_monitor_scale() { return this.scale; },
    get_monitor_in_fullscreen() { return this.fullscreen; },
};
const actors = [];
const workspace = {
    get_work_area_for_monitor: i => areas[i],
    list_windows: () => actors.map(a => a.w),
};
const shell = {
    display, get_window_actors: () => actors,
    workspace_manager: {get_active_workspace: () => workspace},
};
const request = {stable: true, context: {}};
const plan = (options = {}) => planForShell(shell, main, sizes, {...request, ...options});

function actor(rect, monitor = 0) {
    const w = {
        minimized: false, get_monitor: () => monitor,
        located_on_workspace: ws => ws === workspace, showing_on_its_workspace: () => true,
        get_frame_rect: () => rect, get_buffer_rect: () => rect,
        get_title() { throw new Error('must never inspect titles'); },
    };
    return {
        w, get_meta_window: () => w, is_mapped: () => true, get_paint_opacity: () => 255,
        get_transformed_position: () => [rect.x, rect.y],
        get_transformed_size: () => [rect.width, rect.height],
    };
}

check(plan().rect.x === 60 && plan().rect.y === 24, 'panel reserved');
display.focus_window = actor(areas[1], 1).w;
check(plan().rect.x === -40 && plan({monitor: 0}).rect.x === 60, 'monitor preference');
display.focus_window = {get_monitor: () => undefined};
check(!plan(), 'unknown focused monitor fell back to primary');
display.focus_window = null;
check(!plan({monitor: null}), 'invalid explicit monitor fell back to primary');
check(!plan({monitor: 2}) && !plan({stable: false}) && !plan({context: null}), 'invalid request');

const dialog = actor(box(20, 24, 32, 60), 1);
actors.push(dialog);
check(plan().rect.x === 60, 'edge after padding');
dialog.w.get_buffer_rect = () => box(20, 24, 32.1, 60);
check(!plan(), 'shadow crossed the gap');
dialog.w.get_buffer_rect = dialog.w.get_frame_rect;
dialog.get_transformed_position = () => [20.1, 24];
check(!plan(), 'transformed actor bounds');
dialog.is_mapped = () => false;
check(!plan(), 'missing visible actor');
dialog.w.minimized = true;
check(plan(), 'minimized');
dialog.w.minimized = false;
dialog.w.located_on_workspace = () => false;
check(plan(), 'other workspace');
dialog.is_mapped = () => true;
check(!plan(), 'visible across workspaces');
actors.pop();

const first = plan();
const view = actor(first.rect);
actors.push(view);
const current = {verifiedTarget: view.w};
const next = {...request, ...current};
view.is_mapped = () => false;
check(first.revalidate(next), 'hidden verified view before first frame');
view.is_mapped = () => true;
check(first.revalidate(next), 'new verified view');
check(plan(current).rect.x === 60 && plan().rect.x === 12, 'exclude verified target only');
check(!plan({verifiedTarget: actor(first.rect).w}), 'missing target');
const replacement = actor(first.rect);
actors[0] = replacement;
check(!first.revalidate({...request, verifiedTarget: replacement.w}), 'target swapped');
actors[0] = view;
check(!first.revalidate(next), 'revived after swap');

function invalidate(obj, key, value) {
    const old = obj[key];
    const pending = plan(current);
    check(pending.revalidate(next), 'initial fit');
    obj[key] = value;
    check(!pending.revalidate(next), 'did not withdraw on ' + key);
    obj[key] = old;
    check(!pending.revalidate(next), 'revived after ' + key);
}
invalidate(main.sessionMode, 'isLocked', true);
invalidate(main.sessionMode, 'isGreeter', true);
invalidate(main.sessionMode, 'isGreeter', undefined);
invalidate(main.overview, 'visibleTarget', true);
invalidate(main.overview, 'visible', true);
invalidate(display, 'fullscreen', true);
invalidate(display, 'scale', 1);
invalidate(display, 'focus_window', dialog.w);
invalidate(next, 'monitor', 1);
invalidate(view.w, 'get_monitor', () => 1);
invalidate(view, 'is_mapped', () => undefined);
invalidate(shell, 'get_window_actors', () => [view, view]);
const hidden = actor(areas[0]);
hidden.is_mapped = () => false;
hidden.w.minimized = true;
invalidate(shell, 'get_window_actors', () => [view, ...Array(129).fill(hidden)]);
invalidate(workspace, 'list_windows', () => Array(130).fill(view.w));
invalidate(monitors, 0, {});
invalidate(next, 'context', {});
invalidate(next, 'stable', false);
invalidate(view.w, 'minimized', true);
invalidate(view.w, 'get_buffer_rect', () => null);
invalidate(view.w, 'get_frame_rect', () => { throw new Error('gone'); });
invalidate(workspace, 'list_windows', () => [view.w, dialog.w, actor(areas[0]).w]);
invalidate(shell, 'get_window_actors', () => [view, dialog]);
invalidate(areas, 0, box(0, 30, 100, 54));
invalidate(areas, 0, {get x() { throw new Error('monitor gone'); }});
invalidate(view, 'get_transformed_position', () => [61, 24]);
invalidate(shell.workspace_manager, 'get_active_workspace', () => ({...workspace}));

// The Shell surface may occupy the remaining space at x=12. Never
// exclude the app's window or accept a surface that can take input.
const surface = {
    text: 'Synthetic result', get_parent: () => null,
    reactive: false, can_focus: false, clip_to_allocation: true,
    is_mapped: () => true, has_allocation: () => true,
    get_transformed_position: () => [12, 24], get_transformed_size: () => [40, 40],
};
const place = () => planShellSurface(shell, main, sizes, request, surface);
check(!planShellSurface(shell, main, sizes, next, surface), 'excluded a window for a surface');
check(!planShellSurface(shell, main, sizes, request, null), 'missing surface');
const reserved = place();
check(reserved.rect.x === 12 && reserved.revalidate(request), 'wrong surface bounds');
check(!reserved.revalidate(next) && !reserved.revalidate(request), 'switched to window placement');
for (const [key, bad] of [
    ['reactive', true], ['can_focus', true], ['clip_to_allocation', false],
    ['is_mapped', () => false], ['has_allocation', () => false],
    ['get_transformed_position', () => [12.1, 24]],
    ['get_transformed_size', () => [40, 41]],
    ['get_transformed_size', () => { throw new Error('destroyed'); }],
]) {
    const pending = place();
    const original = surface[key];
    surface[key] = bad;
    check(!pending.revalidate(request), 'accepted ' + key);
    surface[key] = original;
    check(!pending.revalidate(request), 'surface revived after ' + key);
}
const shown = place();
actors.push(actor(areas[0]));
check(!place() && !shown.revalidate(request), 'surface covered a window');
actors.pop();
check(!shown.revalidate(request), 'surface revived after overlap');

function watchedMain(signals) {
    return {
        ...main,
        overview: {...main.overview, ...signals},
        sessionMode: {...main.sessionMode, ...signals},
    };
}

// The next observation sees the original desktop in every case.
// Signals must retire even unallocated labels without another paint.
for (const when of ['pending', 'before paint', 'workspace pending', 'workspace visible',
    'overview pending', 'overview visible', 'lock pending', 'lock visible', 'disconnect visible',
    'during observation', 'changed request', 'during text', 'failed text',
    'missing workspace hook', 'missing paint hook',
    'missing overview hook', 'missing mode hook']) {
    const hooks = new Map();
    function connect(name, callback) {
        if (when === 'missing mode hook' && name === 'updated')
            throw new Error('missing signal');
        if ((when === 'missing overview hook' && name === 'showing') ||
            (when === 'missing workspace hook' && name === 'active-workspace-changed') ||
            (when === 'missing paint hook' && name === 'before-paint'))
            return 0;
        check(!hooks.has(name), 'duplicate subscription');
        hooks.set(name, callback);
        return name;
    }
    function disconnect(id) {
        check(hooks.delete(id), 'wrong subscription');
        if (when === 'disconnect visible' && id === 'active-workspace-changed')
            throw new Error('source gone');
    }
    const signals = {connect, disconnect};
    const env = {...shell, stage: signals, workspace_manager: {...shell.workspace_manager, ...signals}};
    let opacity = 0, hides = 0, reads = 0, handle;
    let parent = null, content = surface.text;
    const label = {
        ...surface,
        get_parent: () => parent,
        get_opacity: () => opacity,
        set_opacity: value => { opacity = value; },
        hide: () => { hides++; },
        get text() { return content; },
        set text(value) {
            content = value;
            if (value && when === 'during text')
                handle.cancel();
            if (value && when === 'failed text')
                throw new Error('label failed');
        },
    };
    function observe() {
        reads++;
        if (handle && when === 'during observation')
            handle.cancel();
        if (handle && when === 'changed request')
            return {...request, context: {}};
        return request;
    }
    for (const invalid of [{get_parent: () => ({})}, {accessible_name: 'Separate name'}, {text: null}])
        check(!prepareSurface(env, watchedMain(signals), sizes, observe, {...label, ...invalid}) && !reads,
            'accepted an attached or unsupported label');
    handle = prepareSurface(env, watchedMain(signals), sizes, observe, label);
    if (['missing workspace hook', 'missing overview hook', 'missing mode hook'].includes(when)) {
        check(!handle && hides === 1 && !hooks.size, when);
        continue;
    }
    const signal = when.startsWith('lock') ? 'updated'
        : when.startsWith('overview') ? 'showing' : 'active-workspace-changed';
    const changed = hooks.get(signal);
    check(handle && changed && !opacity && label.text === '' && hooks.size === 3, 'surface not pending');
    parent = {remove_child(child) {
        check(child === label && child.text === '', 'detached a readable label');
        parent = null;
    }};
    check(!prepareSurface(env, watchedMain(signals), sizes, observe, label), 'two handles for one actor');
    if (when === 'pending')
        handle.cancel();
    if (when.endsWith(' pending'))
        changed();
    const visible = when === 'before paint' || when.endsWith(' visible');
    check(handle.reveal() === visible && opacity === (visible ? 255 : 0), 'wrong reveal at ' + when);
    check(label.text === (visible ? surface.text : ''), 'wrong label text at ' + when);
    const paint = hooks.get('before-paint');
    if (visible) {
        check(paint && !handle.reveal(), 'repeated reveal');
        if (when.endsWith(' visible')) {
            paint();
            let failure;
            try {
                changed();
            } catch (error) {
                failure = error.message;
            }
            check(failure === (when === 'disconnect visible' ? 'source gone' : undefined),
                'unexpected disconnect result');
        } else {
            handle.cancel();
        }
    }
    check(!opacity && hides === 1 && !hooks.size && !parent && label.text === '',
        'incomplete cancellation at ' + when);
    const count = reads;
    changed();
    paint?.();
    handle.cancel();
    check(!handle.reveal() && !opacity && hides === 1 && reads === count, 'stale surface callback');
}

// A launch must survive the credential lookup and every later paint.
// Losing the name even briefly invalidates the session.
for (const when of ['lost', 'replaced', 'disable', 'detach error', 'expiry', 'interrupt', 'during prepare', 'during reveal',
    'wrong name', 'wrong sender', 'no owner', 'no signal', 'unreadable', 'closed bus',
    'wrong pid', 'no pid', 'string pid', 'lookup error', 'already exited', 'bad path',
    'disabled during lookup', 'replaced during lookup', 'exit during lookup', 'exit before reveal', 'exit before paint']) {
    const hooks = new Map();
    const signals = {
        connect(name, callback) {
            if (when === 'no signal')
                return 0;
            check(!hooks.has(name), 'duplicate hook');
            hooks.set(name, callback);
            return name;
        },
        disconnect: id => check(hooks.delete(id), 'unknown hook'),
    };
    const env = {...shell, stage: signals, workspace_manager: {...shell.workspace_manager, ...signals}};
    let lateReads = 0;
    const sender = ':1.7';
    let owner = when === 'no owner' ? null : sender;
    let closed = false;
    const connection = {is_closed: () => closed};
    const proxy = {
        ...signals,
        get_connection: () => connection,
        get_name: () => when === 'wrong name' ? 'other.app' : APP_ID,
        get_name_owner() {
            if (when === 'unreadable')
                throw new Error('lost proxy');
            return owner;
        },
    };
    let identifier = when === 'already exited' ? null : '123';
    const child = {get_identifier: () => identifier};
    let queries = 0;
    const lookup = async (bus, name) => {
        queries++;
        check(bus === connection && name === sender, 'wrong credential query');
        if (when === 'lookup error')
            throw new Error('bus timeout');
        if (when === 'wrong pid')
            return 456;
        if (when === 'string pid')
            return '123';
        return when === 'no pid' ? null : 123;
    };
    let now = 9, timeout;
    const clock = {
        nowUs: () => now,
        at(deadline, callback) {
            check(deadline === 10 && !timeout, 'wrong or duplicate timer');
            timeout = callback;
            return () => { timeout = null; };
        },
    };
    let generation = 0;
    const newPath = () => when === 'bad path' ? 'not a path' : '/test/r' + ++generation;
    let detached = 0;
    function detach() {
        detached++;
        if (when === 'detach error')
            throw new Error('receiver gone');
    }
    const sessionMain = watchedMain(signals);
    const session = createSurfaceSession(env, sessionMain, proxy,
        when === 'wrong sender' ? ':1.8' : sender, child, lookup, clock, newPath, detach);
    if (['wrong name', 'wrong sender', 'no owner', 'no signal', 'unreadable'].includes(when)) {
        check(!session && detached === 1 && !hooks.size && !queries, 'invalid session at ' + when);
        continue;
    }
    check(session.revealPath === null, 'published a path before verification');
    const changed = hooks.get('notify::g-name-owner');
    let opacity = 0, hides = 0, reads = 0;
    const label = () => ({...surface, get_opacity: () => opacity, set_opacity: value => { opacity = value; },
        hide: () => { hides++; }});
    let sequence = 0;
    const prepare = (observe, actor, serial = ++sequence) =>
        session.prepare({connection, sender, path: session.revealPath, sequence: serial}, sizes,
            () => ({sequence: serial, expiresAtUs: 10, ...observe()}), actor);
    const early = () => { reads++; return request; };
    session.cancelThrough({connection, sender, sequence: 99});
    check(!prepare(early, label()) && !reads, 'prepared before verification');
    if (when === 'disabled during lookup')
        session.disable();
    if (when === 'replaced during lookup') {
        owner = ':1.8';
        changed();
        owner = sender;
    }
    if (when === 'exit during lookup')
        identifier = null;
    const ready = await session.ready;
    if (['wrong pid', 'no pid', 'string pid', 'lookup error', 'already exited', 'bad path',
        'disabled during lookup', 'replaced during lookup', 'exit during lookup'].includes(when)) {
        check(!ready && detached === 1 && !hooks.size && !prepare(early, label()) && !reads,
            'accepted a failed or stale lookup at ' + when);
        continue;
    }
    check(ready && !detached && queries === 1, 'missing launch check');
    const path = session.revealPath;
    if (when === 'closed bus') {
        // The proxy still caches the old owner until its notification.
        closed = true;
        check(!prepare(early, label()) && !reads && detached === 1 && !hooks.size && session.revealPath === null,
            'dispatched queued reveal on a closed bus');
        continue;
    }
    for (const invalid of [null, {}, {connection, sender, sequence: 99},
        {connection: {}, sender, path, sequence: 99}, {connection, sender: ':1.8', path, sequence: 99}])
        check(!session.prepare(invalid, sizes, early, label()) && !reads, 'wrong reveal source');
    for (const bad of [0, -1, 1.1, '3', NaN, Infinity, 2 ** 32])
        check(!prepare(early, label(), bad) && !reads, 'bad reveal sequence');
    const refused = ++sequence;
    const large = [{width: 1000, height: 1000}];
    check(!session.prepare({connection, sender, path: session.revealPath, sequence: refused}, large,
        () => ({...request, sequence: refused, expiresAtUs: 10}), label()),
        'placed an oversized label');
    check(!prepare(early, label(), refused) && !reads, 'retried a refused request');
    if (when === 'interrupt') {
        const cancel = n => session.cancelThrough({connection, sender, sequence: n});
        // GObject notifications can retire the request inside any setter.
        // Record effects outside the callbacks: allocation catches errors.
        for (const at of ['position', 'size', 'attach', 'allocate', 'error', 'missing',
            'expiry', 'reactive', 'text', 'shifted', 'resized', 'reentrant']) {
            const steps = [];
            let parent = null, nested = false;
            function step(name) {
                steps.push(name);
                if (at === name)
                    cancel(sequence);
            }
            sessionMain.uiGroup = {
                add_child() {
                    parent = this;
                    step('attach');
                    if (at === 'reentrant')
                        nested = handle.allocate() || handle.reveal();
                },
                remove_child() { parent = null; },
            };
            const actor = {
                ...label(),
                get_parent: () => parent,
                set_position(x, y) { step(x === 12 && y === 24 ? 'position' : 'wrong position'); },
                set_size(w, h) { step(w === 40 && h === 40 ? 'size' : 'wrong size'); },
                get_allocation_box() {
                    step(parent ? 'allocate' : 'wrong allocation');
                    if (at === 'error')
                        throw new Error('layout failed');
                    if (at === 'expiry')
                        now = 10;
                    if (at === 'text')
                        this.text = 'Unexpected';
                    return {x1: at === 'shifted' ? 13 : 12, y1: 24, x2: 52, y2: at === 'resized' ? 65 : 64};
                },
                has_allocation: () => at !== 'missing',
                reactive: at === 'reactive',
            };
            const handle = prepare(() => request, actor);
            const success = at === 'reentrant';
            check(handle.allocate() === success && !nested && !handle.allocate(), 'allocation at ' + at);
            check(actor.text === '' && !opacity, 'premature content at ' + at);
            if (success) {
                check(parent && handle.reveal() && opacity === 255, 'no reveal after layout');
                handle.cancel();
            }
            const order = ['position', 'size', 'attach', 'allocate'];
            const expected = order.includes(at) ? order.slice(0, order.indexOf(at) + 1) : order;
            check(at === 'reactive' ? !steps.length : steps.join() === expected.join(), 'layout steps at ' + at);
            check(!parent && !timeout && !opacity && hooks.size === 1 && !handle.reveal(),
                'live label after cancellation at ' + at);
            now = 9;
            check(!prepare(early, label(), sequence) && !reads, 'replayed allocation at ' + at);
        }
        for (const at of ['prepare', 'reveal', 'paint']) {
            let interrupt = at === 'prepare';
            const handle = prepare(() => {
                if (interrupt)
                    cancel(sequence);
                return request;
            }, label());
            if (at === 'prepare') {
                check(!handle, 'prepared a cancelled request');
            } else {
                interrupt = at === 'reveal';
                check(handle.reveal() === !interrupt, 'wrong reveal on interruption');
                if (at === 'paint') {
                    interrupt = true;
                    hooks.get('before-paint')();
                }
            }
            check(!timeout && !opacity && hooks.size === 1, 'incomplete cancellation at ' + at);
        }
        const active = prepare(() => request, label());
        check(active.reveal(), 'no fresh reveal');
        const paint = hooks.get('before-paint');
        for (const invalid of [null, {}, {connection: {}, sender, sequence: 99},
            {connection, sender: ':1.8', sequence: 99}])
            session.cancelThrough(invalid);
        for (const bad of [0, -1, 99.5, '99', NaN, Infinity, 2 ** 32, sequence - 1])
            cancel(bad);
        check(opacity === 255 && timeout, 'invalid cancellation hid the current result');
        // The newest request may still be in transit or have lost the
        // busy slot. A mask must also clear the older visible label.
        check(!prepare(early, label()) && !reads, 'overlapping reveal');
        const through = sequence + 2;
        cancel(through);
        cancel(through);
        paint();
        check(!opacity && !timeout && hooks.size === 1, 'mask missed the older result');
        session.disable();
        const rebound = createSurfaceSession(env, watchedMain(signals), proxy, sender, child, lookup, clock, newPath);
        check(await rebound.ready, 'could not rebind after cancellation');
        cancel(99); // Disabled receiver cannot spend a later sequence.
        const late = {connection, sender, path: rebound.revealPath, sequence: through};
        check(!rebound.prepare(late, sizes, early, label()) && !reads, 'rebind revived cancelled work');
        const fresh = {...late, sequence: through + 1};
        const next = rebound.prepare(fresh, sizes,
            () => ({...request, sequence: fresh.sequence, expiresAtUs: 10}), label());
        check(next.reveal(), 'cancellation blocked a later request');
        rebound.cancelThrough(late);
        paint();
        check(opacity === 255, 'stale cancellation hid the next result');
        rebound.disable();
        check(!opacity && !timeout && !hooks.size && queries === 2, 'leaked cancellation state');
        continue;
    }
    if (when === 'expiry') {
        check(!prepare(() => { throw new Error('lost result'); }, label()), 'unreadable result');
        for (const invalid of [{sequence: 0}, {context: 'card'}, {expiresAtUs: undefined},
            {expiresAtUs: Infinity}, {expiresAtUs: 9}, {expiresAtUs: 10.5}]) {
            check(!prepare(() => ({...request, ...invalid}), label()) && !timeout, 'stale result');
            check(!prepare(early, label(), sequence) && !reads, 'retried a stale result');
        }
        for (const event of ['timer', 'stop', 'mask', 'replaced', 'extended', 'expired', 'layout']) {
            const result = {...request};
            const pending = prepare(() => result, label());
            check(pending && timeout, 'no expiry timer');
            const fire = timeout;
            if (event === 'timer') {
                now = 10;
                fire();
            } else if (event === 'stop') {
                pending.cancel();
            } else if (event === 'mask') {
                result.stable = false;
            } else if (event === 'replaced') {
                result.context = {};
            } else if (event === 'extended') {
                result.expiresAtUs = 11;
            } else if (event === 'layout') {
                env.get_window_actors = () => { now = 10; return actors; };
            } else {
                now = 10;
            }
            check(!pending.reveal() && !opacity && !timeout && hooks.size === 1,
                'stale reveal at ' + event);
            now = 9;
            env.get_window_actors = shell.get_window_actors;
            const visible = prepare(() => request, label());
            fire();
            check(visible.reveal() && opacity === 255, 'old timer hit a fresh label');
            now = 10;
            hooks.get('before-paint')();
            check(!opacity && !timeout && hooks.size === 1, 'painted at the deadline');
            now = 9;
        }
        clock.at = () => { throw new Error('no timer'); };
        check(!prepare(() => request, label()) && hooks.size === 1, 'kept a label without a timer');
        session.disable();
        check(!hooks.size && queries === 1, 'expiry left an observer or queried the bus');
        continue;
    }
    const first = prepare(() => request, label());
    check(first && !prepare(() => request, label()), 'accepted overlapping requests');
    first.cancel();
    for (const replay of [sequence, sequence - 1, refused])
        check(!prepare(early, label(), replay) && !reads, 'retried a busy or cancelled request');
    function observe() {
        reads++;
        if (when === 'during prepare' && reads === 1) {
            check(!prepare(() => request, label()), 'nested prepare');
            session.disable();
            env.get_window_actors = () => { lateReads++; return actors; };
        }
        if (when === 'during reveal' && reads === 2)
            changed();
        return request;
    }
    const next = prepare(observe, label());
    first.cancel();
    if (when === 'during prepare')
        check(!next && !lateReads, 'read the desktop after disable');
    else if (when === 'exit before reveal') {
        identifier = null;
        check(!next.reveal() && reads === 1, 'observed a request after exit');
    } else if (when !== 'lost')
        check(next.reveal() === (when !== 'during reveal'), 'wrong reveal at ' + when);
    const paint = hooks.get('before-paint');
    if (when === 'exit before paint') {
        identifier = null;
        const before = reads;
        paint();
        check(reads === before, 'paint observed a request after exit');
    } else if (when === 'disable') {
        session.disable();
    } else if (when === 'detach error') {
        let failure;
        try {
            changed();
        } catch (error) {
            failure = error.message;
        }
        check(failure === 'receiver gone', 'missing disconnect failure');
    } else {
        owner = when === 'replaced' ? ':1.8' : null;
        changed();
        owner = sender;
    }
    // No allocation or hide for a request refused during preparation.
    const expectedHides = when === 'during prepare' ? 1 : 2;
    check(!opacity && hides === expectedHides && !timeout && !hooks.size, 'incomplete teardown at ' + when);
    const count = reads;
    paint?.();
    changed();
    session.disable();
    check(detached === 1, 'listener not removed exactly once at ' + when);
    check(session.revealPath === null, 'retired path still published');
    check(queries === 1 && !next?.reveal() && !prepare(observe, label()) && reads === count,
        'retired session revived at ' + when);
    if (when === 'disable' || when === 'lost') {
        const rebound = createSurfaceSession(env, watchedMain(signals), proxy, sender, child, lookup, clock, newPath);
        check(await rebound.ready, 'could not rebind the same launch');
        // The app issued this number before disconnect, but the old
        // receiver never consumed it. It is above the last spent number.
        const delayed = {connection, sender, path, sequence};
        check(!rebound.prepare(delayed, sizes, early, label()) && reads === count,
            'undelivered request reached the new receiver');
        const last = {connection, sender, path: rebound.revealPath, sequence: sequence - 1};
        check(!rebound.prepare(last, sizes, early, label()) && reads === count, 'rebind reset the sequence');
        const final = {...last, sequence: 0xffffffff};
        const end = rebound.prepare(final, sizes,
            () => ({...request, sequence: final.sequence, expiresAtUs: 10}), label());
        check(end, 'refused the last uint32');
        end.cancel();
        check(!rebound.prepare({...last, sequence: 1}, sizes, early, label()), 'wrapped to the first request');
        rebound.disable();
        check(!hooks.size, 'rebind left an observer');
    }
}

// Reuse never substitutes another free position. A later unmap,
// opacity change or overlap must permanently retire the request.
const reuse = () => planReuse(shell, main, sizes, next);
check(!planReuse(shell, main, sizes, request), 'reuse without a verified window');
check(!planReuse(shell, main, [{width: 20, height: 20}], next), 'reuse would resize');
for (const [method, value] of [
    ['is_mapped', false], ['get_paint_opacity', 254], ['get_paint_opacity', undefined],
]) {
    const held = reuse();
    check(held?.revalidate(next), 'could not reuse the open view');
    const original = view[method];
    view[method] = () => value;
    check(!reuse() && !held.revalidate(next), 'accepted a hidden or fading view');
    view[method] = original;
    check(!held.revalidate(next), 'reuse revived after remap');
}
const held = reuse();
actors.push(actor(box(90, 24, 10, 10)));
check(plan(current)?.rect.x === 42, 'expected a free alternative');
check(!reuse() && !held.revalidate(next), 'reuse would move the view');
actors.pop();
check(!held.revalidate(next), 'reuse revived after overlap');

// The first check closes the gap between planning and subscribing.
// Replaying a queued callback after withdrawal must not read the desktop.
for (const cause of ['overlap', 'lost owner', 'stale start', 'stop']) {
    let paint, observations = 0, disconnects = 0, withdrawals = 0;
    const stage = {
        connect(name, callback) {
            check(name === 'before-paint', 'late paint hook');
            paint = callback;
            return 7;
        },
        disconnect(id) {
            check(id === 7, 'wrong hook disconnected');
            disconnects++;
        },
    };
    const plan = reuse();
    let lost = cause === 'stale start';
    const arm = createReuseGuard(stage, () => { withdrawals++; });
    const stop = arm(next.context, plan, () => {
        observations++;
        if (lost)
            throw new Error('gone');
        return next;
    });
    check(observations === 1 && Boolean(stop) === !lost, 'missed initial check');
    if (stop) {
        paint();
        check(observations === 2 && !withdrawals, 'unexpected withdrawal');
        if (cause === 'overlap') {
            actors.push(actor(box(90, 24, 10, 10)));
            paint();
            actors.pop();
        } else if (cause === 'lost owner') {
            lost = true;
            paint();
        } else {
            stop();
        }
    }
    check(withdrawals === 1 && disconnects === 1 && !plan.revalidate(next), 'still active');
    const count = observations;
    stop?.();
    paint();
    check(observations === count && withdrawals === 1 && disconnects === 1, 'stale callback');
}
for (const connect of [() => 0, () => { throw new Error('missing signal'); }]) {
    const plan = reuse();
    let withdrawn = false;
    const arm = createReuseGuard({connect}, () => { withdrawn = true; });
    check(!arm(next.context, plan, () => next) &&
        withdrawn && !plan.revalidate(next), 'missing paint hook left a live plan');
}

// Replacing a request releases the old hook without touching its successor.
// Exercise both a queued callback and replacement inside teardown.
for (const when of ['armed', 'disconnect', 'wrong request']) {
    const hooks = new Map(), withdrawn = [];
    let serial = 0, stopSecond, reads = 0;
    const second = {...next, context: 'second'};
    const replacement = planReuse(shell, main, sizes, second);
    const arm = createReuseGuard({
        connect(_, paint) {
            hooks.set(++serial, paint);
            return serial;
        },
        disconnect(id) {
            hooks.delete(id);
            if (id === 1 && when === 'disconnect')
                stopSecond = arm('second', replacement, () => second);
        },
    }, id => withdrawn.push(id));
    const initial = reuse();
    const stopFirst = arm(next.context, initial, () => { reads++; return next; });
    const stalePaint = hooks.get(1);
    if (when === 'disconnect')
        stopFirst();
    else
        // Even a plan and observation that agree with each other cannot
        // authorize a different request.
        stopSecond = arm(when === 'armed' ? 'second' : 'wrong', replacement, () => second);
    stalePaint();
    stopFirst();
    check(reads === 1 && !initial.revalidate(next), 'retired guard still active');
    if (when === 'wrong request') {
        check(!stopSecond && !replacement.revalidate(second), 'accepted invalid replacement');
    } else {
        check(!withdrawn.length && hooks.size === 1 && hooks.has(2), 'old guard masked the replacement');
        stopSecond();
        stopSecond();
    }
    const expected = when === 'wrong request' ? 'wrong' : 'second';
    check(!hooks.size && withdrawn.join() === expected, 'wrong request withdrawn');
}

// Cleanup must still suppress the surface if one teardown step throws.
for (const failure of ['cancel', 'disconnect']) {
    const events = [];
    function record(step) {
        events.push(step);
        if (step === failure)
            throw new Error(step);
    }
    const stage = {connect: () => 1, disconnect: () => record('disconnect')};
    const plan = {revalidate: () => true, cancel: () => record('cancel')};
    const arm = createReuseGuard(stage, () => record('withdraw'));
    const stop = arm(next.context, plan, () => next);
    try {
        stop();
    } catch (error) {
        check(error.message === failure, 'unexpected error');
    }
    stop();
    check(events.join() === 'cancel,disconnect,withdraw', 'incomplete teardown');
}

const stopped = plan(current);
const stale = plan(current);
stopped.cancel();
let reads = 0;
shell.get_window_actors = () => { reads++; return actors; };
check(!stale.revalidate({...next, context: {}}) && !reads, 'read after connection change');
check(!stopped.revalidate(next) && !reads, 'read after cancellation');
console.log('Shell snapshot, monitor, shadow, identity and withdrawal checks passed.');
