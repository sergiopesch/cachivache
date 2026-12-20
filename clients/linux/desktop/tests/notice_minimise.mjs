// GNOME Shell --automation-script, only in a disposable headless session.
import {createNoticeCommit, parseNoticePublication, queueNotice} from '../shell/notice_commit.mjs';
import {planReuse} from '../shell/snapshot.mjs';
import {createReuseGuard} from '../shell/withdrawal.mjs';
import {APP_ID, matchesResultsWindow} from '../shell/target.mjs';
import Meta from 'gi://Meta';
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';
import GLib from 'gi://GLib';
import GLibUnix from 'gi://GLibUnix';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {createTestWindow, destroyTestWindows, sleep, waitTestWindows} from 'resource:///org/gnome/shell/ui/scripting.js';

Gio._promisify(Gio.SocketClient.prototype, 'connect_async', 'connect_finish');

async function waitFor(condition) {
    for (let i = 0; i < 100; i++) {
        if (condition())
            return;
        await sleep(25);
    }
    throw new Error('Window did not reach the expected state');
}

async function createHelper(maximized) {
    await createTestWindow({maximized, width: 640, height: 680, alpha: false});
    await waitTestWindows();
    const helper = global.get_window_actors().find(a =>
        a.get_meta_window().get_wm_class() === 'org.gnome.Shell.PerfHelper');
    if (!helper)
        throw new Error('Missing opaque test window');
    return helper;
}

async function pinHelper(win) {
    const helper = await createHelper(false);
    const top = helper.get_meta_window();
    await waitFor(() => top.has_focus() && top.get_frame_rect().height >= 680);
    await waitFor(() => win.get_frame_rect().height > 500);
    win.move_frame(false, 110, 120);
    top.move_frame(false, 750, 100);
    top.make_above();
    win.activate(global.get_current_time());
    await waitFor(() => top.is_above() && win.has_focus() && top.get_frame_rect().x >= 700);
    await sleep(350);
    if (!win.has_focus())
        throw new Error('Results did not keep focus after setup');
    let changed = false;
    const signal = global.display.connect('notify::focus-window', () => {
        changed ||= global.display.focus_window !== win;
    });
    return {helper, checkFocus() {
        global.display.disconnect(signal);
        if (changed || !win.has_focus())
            throw new Error('Focus left Results during the overlay test');
    }};
}

// Private fixture only. The original plan must survive from before
// sampling to the final check. In the return test, keep the writer
// open through delivery and close it synchronously on withdrawal.
function watchNotice(results, revoke) {
    const request = {};
    const observe = () => ({stable: true, context: request, verifiedTarget: results});
    const plan = () => planReuse(global, Main, [results.get_buffer_rect()], observe());
    const reuse = plan();
    let withdrawn = false;
    const arm = createReuseGuard(global.stage, () => {
        withdrawn = true;
        revoke?.();
    });
    const stop = reuse && arm(request, reuse, observe);
    return {
        results,
        eligible: Boolean(stop),
        get withdrawn() { return withdrawn; },
        clear: () => Boolean(plan()),
        valid: () => Boolean(stop && results.has_focus() && reuse.revalidate(observe())),
        stop,
    };
}

async function coverResults(actor, partial, pinned = null) {
    const helper = pinned?.helper ?? await createHelper(!partial);
    const top = helper.get_meta_window();
    const results = actor.get_meta_window();
    const watch = pinned && (pinned.watch ?? watchNotice(results));
    if (pinned && (!watch.eligible || !results.has_focus()))
        throw new Error('Expected clear Results before overlap');
    if (partial && !pinned)
        await waitFor(() => top.has_focus() && top.get_frame_rect().height >= 680);
    function moveOverView() {
        // Keep 30 logical pixels of the title bar exposed.
        const r = results.get_frame_rect();
        top.move_frame(false, r.x - 80, r.y + 30);
    }
    function covered() {
        const target = results.get_frame_rect();
        const cover = top.get_frame_rect();
        if (partial) {
            if (cover.y !== target.y + 30)
                return false;
            target.y += 30;
            target.height -= 30;
        }
        return actor.visible && !results.minimized && helper.visible &&
            helper.opacity === 255 && helper.scale_x === 1 && helper.scale_y === 1 &&
            (pinned ? results.has_focus() && top.is_above() : top.has_focus()) &&
            global.display.sort_windows_by_stacking([results, top])[1] === top &&
            cover.contains_rect(target);
    }

    if (pinned) {
        let first = null;
        const paint = global.stage.connect('paint-view', () => {
            if (first === null && covered())
                first = watch.withdrawn;
        });
        try {
            moveOverView();
            await waitFor(() => first !== null);
            if (!first)
                throw new Error('Shell missed the first covered paint');
        } finally {
            global.stage.disconnect(paint);
        }
    } else if (partial) {
        moveOverView();
    }
    await waitFor(covered);
    if (pinned && (!watch.withdrawn || watch.clear()))
        throw new Error('Shell allowed overlap');
    // Observe the compositor without scheduling frames for the covered client.
    let stayedCovered = true;
    const id = global.stage.connect('after-paint', () => {
        stayedCovered &&= covered();
    });
    return async () => {
        global.stage.disconnect(id);
        if (!stayedCovered || !covered())
            throw new Error('Notice did not stay covered');
        pinned?.checkFocus();
        await destroyTestWindows();
        await waitFor(() => !global.get_window_actors().includes(helper));
        if (pinned && (watch.valid() || !watch.clear()))
            throw new Error('Expected only a fresh plan to work after uncovering');
    };
}

async function busQuery(method, name) {
    const result = await Gio.DBus.session.call('org.freedesktop.DBus',
        '/org/freedesktop/DBus', 'org.freedesktop.DBus', method,
        new GLib.Variant('(s)', [name]), null, Gio.DBusCallFlags.NONE, 1000, null);
    return result.deepUnpack()[0];
}

// One hub and a separate, revocable writer per update.
function startHub(script, name, number, deadline, kind, supervisor) {
    const hub = supervisor ? null : Gio.Subprocess.new(['/usr/bin/python3', script],
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
    const pid = supervisor ? supervisor[0] : Number(hub.get_identifier());
    let channel, headers, output;
    async function connect(address) {
        const connection = await Gio.SocketClient.new().connect_async(Gio.UnixSocketAddress.new(address), null);
        if (connection.get_socket().get_credentials().get_unix_pid() !== pid) {
            connection.close(null);
            throw new Error('Unexpected notice hub');
        }
        return connection;
    }
    const header = word => headers.write_all(new TextEncoder().encode(word + '\n'), null);
    async function read() {
        const [line] = await output.read_line_async(GLib.PRIORITY_DEFAULT, null);
        if (line === null)
            throw new Error('Hub closed before its reply');
        return new TextDecoder().decode(line);
    }
    const token = (GLib.uuid_string_random() + GLib.uuid_string_random()).replaceAll('-', '');
    let control, writer, publication, finished = false, current = number;
    let source = 0;
    async function receive(serial, published = false) {
        // Wait asynchronously for send_fds to finish. Never block Shell on a missing fd.
        if (!published && await read() !== `writer ${serial}`)
            throw new Error('Missing notice writer');
        writer = GioUnix.OutputStream.new(control.receive_fd(null), true);
        const stream = new Gio.DataInputStream({base_stream: control.get_input_stream(), close_base_stream: false});
        const [line] = await stream.read_line_async(GLib.PRIORITY_DEFAULT, null);
        publication = parseNoticePublication(line && new TextDecoder().decode(line), kind, GLib.get_monotonic_time());
        return publication.deadlineUs;
    }
    function close() {
        writer?.close(null);
        writer = null;
    }
    async function afterLookup(action) {
        if (await read() !== `checked ${current}`)
            throw new Error('Expected a successful owner check');
        header(await action());
    }
    return {
        async launch() {
            if (supervisor)
                channel = await connect(supervisor[1]);
            headers = channel ? channel.get_output_stream() : hub.get_stdin_pipe();
            output = new Gio.DataInputStream({base_stream: channel ? channel.get_input_stream() : hub.get_stdout_pipe()});
            header(JSON.stringify([name, number, deadline, kind, token, Boolean(supervisor)]));
            const [stage, address] = JSON.parse(await read());
            control = await connect(address);
            control.get_socket().set_blocking(false);
            return JSON.stringify([stage, token]);
        },
        receive,
        // One outstanding publication. Wait for SCM_RIGHTS on the private
        // socket without consuming its first byte or blocking Shell.
        readable: () => Boolean(control.get_socket().condition_check(GLib.IOCondition.IN) & GLib.IOCondition.IN),
        publication() {
            if (source || writer)
                throw new Error('Notice channel busy');
            return new Promise(resolve => {
                source = GLibUnix.fd_add_full(GLib.PRIORITY_DEFAULT, control.get_socket().get_fd(),
                    GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR, (_fd, condition) => {
                        source = 0;
                        resolve({condition});
                        return GLib.SOURCE_REMOVE;
                    });
            });
        },
        async published(serial) {
            const deadline = await receive(serial, true);
            header('observed');
            const [number, fault] = JSON.parse(await read());
            if (number !== serial || typeof fault !== 'string' || deadline <= GLib.get_monotonic_time())
                throw new Error('Unexpected publication sequence or deadline');
            current = serial;
            return {deadline, fault};
        },
        renew: replacement => header(JSON.stringify(replacement)),
        matches: (cid, ack) => publication.matches(cid, ack),
        async next(serial, until, fault) {
            header(JSON.stringify([serial, until, fault]));
            const cutoff = await receive(serial);
            current = serial;
            return cutoff;
        },
        write: word => writer.write_all(new TextEncoder().encode(word + '\n'), null),
        close,
        async seen() {
            if (await read() !== `seen ${current}`)
                throw new Error('Missing shown at hub');
        },
        async result(afterCheck) {
            header('resume');
            if (afterCheck)
                await afterLookup(afterCheck);
            return read();
        },
        directResult: read,
        async disconnect(action) {
            await afterLookup(action);
            if (await read() !== `retired ${current}`)
                throw new Error('Missing launcher loss before shown');
        },
        async finish() {
            // Python waits for StageLink to disconnect when closing the server.
            if (channel) {
                channel.close(null); // GTK waits for the supervised process to exit.
            } else {
                headers.close(null);
                await hub.wait_check_async(null);
            }
            finished = true;
        },
        stop() {
            if (source) {
                GLib.Source.remove(source);
                source = 0;
            }
            close();
            channel?.close(null);
            headers?.close(null);
            control?.close(null);
            if (hub && !finished)
                hub.force_exit();
        },
    };
}

export async function run() {
    if (!global.backend.is_headless() || GLib.getenv('WAYLAND_DISPLAY') !== 'cv-target-test' ||
        GLib.getenv('GSETTINGS_BACKEND') !== 'memory')
        throw new Error('Private session required');
    Main.overview.hide();
    await waitFor(() => !Main.overview.visible && !Main.overview.visibleTarget);
    const fixture = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('notice_map.py');
    const focus = GLib.getenv('NOTICE_FOCUS') === '1';
    const guard = GLib.getenv('NOTICE_GUARD') === '1';
    const above = GLib.getenv('NOTICE_ABOVE') === '1';
    const delivery = GLib.getenv('NOTICE_RETURN');
    if (delivery && !['camera', 'tryon'].includes(delivery))
        throw new Error('Expected camera or tryon');
    const trial = GLib.getenv('NOTICE_JOB');
    const session = trial === 'session';
    const direct = session && GLib.getenv('NOTICE_DIRECT') === '1';
    const processCount = session ? (direct ? 16 : 20) : 8;
    const loss = trial === 'loss';
    const changeOwner = trial === 'restored' || trial === 'owner';
    const reuse = session || loss || changeOwner || trial === 'reuse';
    const separate = reuse || trial === 'process';
    const job = separate || trial === '1';
    const commit = job || GLib.getenv('NOTICE_COMMIT') === '1';
    if (commit && !delivery)
        throw new Error('NOTICE_JOB and NOTICE_COMMIT require NOTICE_RETURN');
    const overlay = above || guard || delivery;
    if ([focus, above, guard, delivery].filter(Boolean).length > 1)
        throw new Error('Choose only one notice fixture');
    const mode = focus ? '--focus' : guard ? '--guard' : above ? '--above' : '--minimise';
    const args = delivery ? ['--delivery', delivery] : [mode];
    if (commit)
        args.push('--commit');
    if (job)
        args.push('--job');
    if (separate)
        args.push('--process');
    if (reuse)
        args.push('--reuse', loss ? 'vanish' : session || changeOwner ? trial : 'overlap');
    const confirmed = [], expectedRecords = [];
    const child = Gio.Subprocess.new(['/usr/bin/python3', fixture.get_path(), ...args],
        Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE);
    const input = new Gio.DataInputStream({base_stream: child.get_stdout_pipe()});
    let uncover, pinned, pending, lastClear, shared, launcher, supervisor;
    const alias = 'org.example.CachivacheTest.Shell';
    async function claim(bus, flags) {
        const result = await bus.call('org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'RequestName', new GLib.Variant('(su)', [alias, flags]),
            null, Gio.DBusCallFlags.NONE, 1000, null);
        if (result.deepUnpack()[0] !== 1)
            throw new Error('Could not acquire private test name');
    }
    async function replaceOwner() {
        await claim(Gio.DBus.session, Gio.BusNameOwnerFlags.REPLACE | Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT);
        if (await busQuery('GetNameOwner', alias) !== Gio.DBus.session.get_unique_name() ||
            !await busQuery('NameHasOwner', launcher.get_unique_name()))
            throw new Error('Expected a new owner with the old connection still alive');
    }
    async function restoreOwner() {
        await replaceOwner();
        await claim(launcher, Gio.BusNameOwnerFlags.REPLACE);
        if (await busQuery('GetNameOwner', alias) !== launcher.get_unique_name())
            throw new Error('Expected the original owner back');
        return 'restored';
    }
    function openLauncher() {
        return Gio.DBusConnection.new_for_address_sync(GLib.getenv('DBUS_SESSION_BUS_ADDRESS'),
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            null, null);
    }
    async function retireLauncher() {
        const name = launcher.get_unique_name();
        launcher.close_sync(null);
        if (await busQuery('NameHasOwner', name))
            throw new Error('Expected the hub launcher to disappear');
        return 'retired';
    }
    let serial = 0, previousAck, queued;
    const earlyPaints = [];
    function resultsActor() {
        const actors = global.get_window_actors().filter(actor =>
            actor.get_meta_window().get_pid() === Number(child.get_identifier()));
        if (actors.length !== 1)
            throw new Error('Expected just the shared window');
        const [actor] = actors;
        if (delivery && !matchesResultsWindow(Meta, actor.get_meta_window(), peer))
            throw new Error('Notice target changed');
        return actor;
    }
    const reply = line => child.get_stdin_pipe().write_all(new TextEncoder().encode(line + '\n'), null);
    let peer, listener, step = reply;
    let hidden = 0, covered = 0, partial = 0, restored = 0;
    try {
        // A second connection lets Shell relinquish its original unique name
        // for this hub while keeping the private test controls available.
        if (session || loss || changeOwner) {
            launcher = openLauncher();
            if (changeOwner)
                await claim(launcher, Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT);
        }
        let reading, publication;
        for (;;) {
            reading ??= input.read_line_async(GLib.PRIORITY_DEFAULT, null);
            if (session && shared && !pending && !publication) {
                const hub = shared;
                queued = queueNotice(global.stage, hub.readable,
                    () => watchNotice(resultsActor().get_meta_window(), hub.close));
                publication = hub.publication();
            }
            // Exercise both orders without making GTK wait. Take the writer
            // first on request 1 and the GTK line first from 15 onwards.
            let event;
            if (!publication || serial >= 14)
                event = await reading;
            else if (serial === 0)
                event = await publication;
            else
                event = await Promise.race([reading, publication]);
            let command = '';
            if (Array.isArray(event)) {
                if (event[0] === null)
                    break;
                command = new TextDecoder().decode(event[0]);
                const paint = command.startsWith('check ');
                // A delayed WebKit reply can also request cover before
                // dispatch. The initial cover setup has no writer yet.
                if (publication && (paint || (command === 'above' && shared.readable()))) {
                    // The writer precedes the card on the stage. Never let an
                    // unsolicited paint wait for a future publication. Leave
                    // this read intact for full identity checks next turn.
                    if (paint) {
                        if (!shared.readable())
                            throw new Error('Paint without a queued publication');
                        earlyPaints.push(serial + 1);
                    }
                    event = await publication;
                    command = '';
                } else {
                    reading = null;
                }
            }
            const published = !Array.isArray(event);
            if (published) {
                publication = null;
                if (event.condition !== GLib.IOCondition.IN)
                    throw new Error('Notice channel lost');
            }
            if (reuse && command.startsWith('supervisor ')) {
                if (supervisor || pending)
                    throw new Error('Unexpected supervisor');
                supervisor = JSON.parse(command.slice(11));
                if (session) {
                    const script = fixture.get_parent().get_child('notice_process.py').get_path();
                    shared = startHub(script, launcher.get_unique_name(), 0, 0, delivery, supervisor);
                    reply(await shared.launch());
                }
                continue;
            }
            if (delivery && command.startsWith('launch ')) {
                if (peer)
                    throw new Error('Duplicate launch');
                const {sender, statusId} = JSON.parse(command.slice(7));
                const owner = await busQuery('GetNameOwner', APP_ID);
                const pid = await busQuery('GetConnectionUnixProcessID', sender);
                if (sender !== owner || pid !== Number(child.get_identifier()))
                    throw new Error('Unexpected notice peer');
                peer = {sender, owner, pid, statusId};
                const bus = Gio.DBus.session;
                const path = '/test/notice/r' + GLib.uuid_string_random().replaceAll('-', '');
                const iface = 'org.example.CachivacheTest';
                listener = bus.signal_subscribe(sender, iface, 'Check', path, null,
                    Gio.DBusSignalFlags.NO_MATCH_RULE, (_, source, address, name, member, payload) => {
                        if (payload.get_type_string() === '(s)')
                            bus.emit_signal(sender, path, iface, 'Ready', payload);
                    });
                // After bootstrap only atomic notice replies go on the pipe.
                step = word => bus.emit_signal(sender, path, iface, 'Step', new GLib.Variant('(s)', [word]));
                reply(bus.get_unique_name() + ' ' + path);
                continue;
            }
            if (focus && command === 'other') {
                await createTestWindow({width: 240, height: 180, alpha: false});
                await waitTestWindows();
                await waitFor(() => global.display.focus_window?.get_wm_class() === 'org.gnome.Shell.PerfHelper');
                step('ok');
                continue;
            }
            const painted = separate && /^check ([1-9][0-9]*) ([A-Za-z0-9_-]{1,64}) ([0-9a-f]{16})$/.exec(command);
            const probe = published ? [null, 'watch', String(serial + 1)] : (guard || delivery) &&
                /^(watch|check|drop|stale) ([1-9][0-9]*)(?: ([1-9][0-9]*))?(?: (fresh|missing|late|overlap|peer|stale|lost|cancel|replace|vanish|owner|restored|replay|retire|delayed|covered))?$/.exec(painted ? `check ${painted[1]}` : command);
            const finish = commit && /^commit ([1-9][0-9]*)$/.exec(command);
            if (direct && command === 'interrupt') {
                if (pending.fault === 'lost') {
                    pending.hub.close();
                } else if (pending.fault === 'vanish' || pending.fault === 'retire') {
                    if (pending.fault === 'vanish')
                        previousAck = pending.ack;
                    await pending.hub.disconnect(retireLauncher);
                } else {
                    throw new Error('Unexpected interruption');
                }
                step('interrupted');
                continue;
            }
            if (direct && command === 'sent') {
                // Only read the outcome. No header releases the job.
                step(await pending.hub.directResult());
                continue;
            }
            if (separate && command === 'sent') {
                await pending.hub.seen();
                step('seen');
                continue;
            }
            if (separate && command === 'resume') {
                if (pending.fault === 'lost')
                    pending.hub.close(); // no overlap, only the writer disappeared
                if (pending.fault === 'owner')
                    await replaceOwner();
                if (pending.fault === 'vanish') {
                    previousAck = pending.ack;
                    await retireLauncher();
                }
                const afterCheck = pending.fault === 'retire' ? retireLauncher :
                    pending.fault === 'restored' ? restoreOwner : null;
                step(await pending.hub.result(afterCheck));
                continue;
            }
            const received = delivery && command === 'received';
            if (!finish && !probe && !received &&
                !['minimise', 'cover', 'partial', 'pin', 'above', 'restore', 'return'].includes(command)) {
                print(command);
                continue;
            }
            const actor = resultsActor();
            const win = actor.get_meta_window();
            if (finish) {
                if (!pending?.sent || !pending.commit || pending.win !== win)
                    throw new Error('Missing original notice');
                const count = confirmed.length;
                pending.commit(Number(finish[1]));
                if (uncover && GLib.get_monotonic_time() >= pending.deadlineUs)
                    throw new Error('Overlap check ran out of time');
                // Report the outcome only after the synchronous record.
                step(confirmed.length > count ? 'recorded' : 'refused');
                continue;
            }
            if (received) {
                if (!pending?.sent)
                    throw new Error('No reply in flight');
                const {watch} = pending;
                pending.hub?.close();
                if (session && launcher.is_closed()) {
                    launcher = openLauncher();
                    shared.renew(launcher.get_unique_name());
                }
                if (!reuse || serial === processCount) {
                    await pending.hub?.finish();
                    pending.hub?.stop();
                    shared = null;
                }
                pending = null;
                if (uncover) {
                    if (!watch.withdrawn || !child.get_stdin_pipe().is_closed())
                        throw new Error('Overlap did not close the pipe');
                    await uncover();
                    uncover = null;
                    // The writer is gone. Signal teardown by minimising
                    // just the private child after the coverage checks.
                    win.minimize();
                    restored++;
                } else {
                    watch.stop?.();
                    step('ok');
                }
                continue;
            }
            if (probe) {
                let [, action, id, deadline, fault] = probe;
                if (session && action === 'watch' && !published)
                    throw new Error('Expected a publication, not an advance notice');
                if (!published && Boolean(fault) !== (separate && action === 'watch'))
                    throw new Error('Unexpected process trial');
                if (!published && Boolean(deadline) !== (commit && action === 'watch'))
                    throw new Error('Unexpected notice deadline');
                if (action === 'watch') {
                    if (pending || id !== String(++serial))
                        throw new Error('Unexpected notice sequence');
                    let hub = shared;
                    if (separate && !hub) {
                        const script = fixture.get_parent().get_child('notice_process.py').get_path();
                        const name = fault === 'peer' ? peer.sender : (launcher ?? Gio.DBus.session).get_unique_name();
                        if (reuse && !supervisor)
                            throw new Error('Missing supervised hub');
                        hub = startHub(script, name, serial, Number(deadline), delivery, supervisor);
                    }
                    // Normal teardown also withdraws the watch. Only a still
                    // outstanding update can revoke its own writer.
                    const closeChild = delivery && pinned && !hub;
                    const revoke = () => {
                        if (hub && pending?.id === id)
                            hub.close();
                        else if (closeChild)
                            child.get_stdin_pipe().close(null);
                    };
                    const watch = published ? queued.take() : watchNotice(win, revoke);
                    queued = null;
                    if (watch.results !== win) {
                        watch.stop?.();
                        throw new Error('Publication changed Results window');
                    }
                    pending = {id, watch, hub, fault};
                    if (published) {
                        // A paint may already be waiting. Keep the original
                        // watch while reading the writer and trial details.
                        ({deadline, fault} = await hub.published(serial));
                        pending.fault = fault;
                    } else if (shared) {
                        deadline = await shared.next(serial, Number(deadline), fault);
                    } else if (hub) {
                        reply(await hub.launch());
                        deadline = await hub.receive(serial);
                        if (reuse)
                            shared = hub;
                    }
                    // A notice already covered at publication has no guard.
                    // No withdrawal callback will close its new writer.
                    if (!watch.eligible || watch.withdrawn)
                        hub?.close();
                    if (job && !['delayed', 'covered', 'queued'].includes(fault))
                        expectedRecords.push(serial);
                    if (commit) {
                        pending.win = win;
                        pending.deadlineUs = Number(deadline);
                        const original = pending;
                        const current = () => pending === original && original.allowed === true &&
                            matchesResultsWindow(Meta, win, peer);
                        pending.commit = createNoticeCommit(Number(id), pending.deadlineUs, watch,
                            current, GLib.get_monotonic_time, number => {
                                confirmed.push(number);
                                // Withhold evidence in the missing trial despite a successful
                                // record. The result signal alone must never start work.
                                if (hub) {
                                    if (fault === 'replay') {
                                        if (!previousAck || previousAck === original.ack)
                                            throw new Error('Expected a new notice after launcher loss');
                                        hub.write(`job ${previousAck}`);
                                    } else if (fault !== 'missing')
                                        hub.write(`job ${fault === 'stale' ? 'stale' : original.ack}`);
                                } else if (job && number !== 2) {
                                    reply(`job ${number}`);
                                }
                            });
                    }
                    if (pinned)
                        pinned.watch = watch;
                    const status = watch.eligible && !watch.withdrawn ? 'armed' : 'blocked';
                    if (session) {
                        const expected = ['covered', 'queued'].includes(fault) ? 'blocked' : 'armed';
                        if (status !== expected)
                            throw new Error(`Notice ${id} was ${status}, expected ${expected}`);
                    } else {
                        step(status);
                    }
                } else if (delivery) {
                    if (action !== 'check' || pending?.id !== id || pending.sent)
                        throw new Error('Expected an unused notice');
                    if (pending.hub) {
                        if (!painted || !pending.hub.matches(painted[2], painted[3])) {
                            pending.hub.close();
                            throw new Error('Notice writer belongs to another publication');
                        }
                        pending.ack = painted[3];
                    }
                    pending.sent = true;
                    // A rejected paint stays rejected even if focus returns.
                    pending.allowed = pending.watch.valid();
                    if (!pending.allowed)
                        pending.watch.stop?.();
                    reply(pending.allowed ? `clear ${id}` : 'denied');
                    if (pinned && !commit) {
                        uncover = await coverResults(actor, true, pinned);
                        pinned = null;
                        partial++;
                    }
                } else if (pending?.id !== id) {
                    reply('denied');
                } else {
                    const {watch} = pending;
                    pending = null;
                    const clear = watch.valid();
                    watch.stop?.();
                    if (action !== 'check' && (!clear || !lastClear))
                        throw new Error('Fault injection requires an unobstructed notice');
                    if (action === 'stale')
                        reply(lastClear);
                    else if (action !== 'drop') {
                        if (clear)
                            lastClear = `clear ${id}`;
                        reply(clear ? lastClear : 'denied');
                    }
                }
                continue;
            }
            if (overlay && command === 'pin') {
                pinned = await pinHelper(win);
                if (session && serial === 14) {
                    // Hold the consumer until a complete overlap has come
                    // and gone while the writer is waiting in the socket.
                    step('ok');
                    await waitFor(shared.readable);
                    const remove = await coverResults(actor, true, pinned);
                    pinned = null;
                    partial++;
                    await remove();
                    restored++;
                    if (!shared.readable())
                        throw new Error('Publication consumed during overlap');
                    continue;
                }
            } else if (overlay && command === 'above') {
                if (!pinned || (guard && !pinned.watch))
                    throw new Error('Missing pinned helper or guard');
                uncover = await coverResults(actor, true, pinned);
                pinned = null;
                partial++;
            } else if (focus && command === 'return') {
                win.activate(global.get_current_time());
                await waitFor(() => win.has_focus());
                await destroyTestWindows();
                restored++;
            } else if (command === 'minimise') {
                win.minimize();
                await waitFor(() => win.minimized && !actor.visible);
                hidden++;
            } else if (command === 'cover' || command === 'partial') {
                uncover = await coverResults(actor, command === 'partial');
                if (command === 'partial')
                    partial++;
                else
                    covered++;
            } else {
                if (uncover) {
                    await uncover();
                    uncover = null;
                } else {
                    if (!win.minimized || actor.visible)
                        throw new Error('Results restored itself');
                    win.unminimize();
                    win.activate(global.get_current_time());
                    await waitFor(() => !win.minimized && actor.visible);
                }
                await waitFor(() => win.has_focus());
                restored++;
            }
            step('ok');
        }
        await child.wait_check_async(null);
        if (focus) {
            if (restored !== 6)
                throw new Error('Missing focus transitions');
            print('Revealed notice checks passed');
            return;
        }
        if (delivery) {
            const expected = separate ? processCount : job ? 4 : commit ? 3 : 6;
            if (job && (confirmed.length !== expectedRecords.length ||
                confirmed.some((n, i) => n !== expectedRecords[i])))
                throw new Error('Unexpected notice records');
            if (commit && !job && (confirmed.length !== 1 || confirmed[0] !== 1))
                throw new Error('Expected only the fresh notice to be recorded');
            if (session) {
                if (earlyPaints.includes(1) || !earlyPaints.includes(15) || !earlyPaints.includes(16))
                    throw new Error('Missing independent GTK paint orders');
                if (direct)
                    print('Session ran without a pause after shown');
                print('Paint before writer dispatch', ...earlyPaints);
            }
            const covers = session ? 4 : loss || changeOwner ? 0 : 1;
            if (pending || shared || uncover || partial !== covers || restored !== covers || serial !== expected)
                throw new Error('Missing return checks');
            print('Notice delivery checks passed');
            return;
        }
        if (overlay) {
            if (pending || partial !== 2 || restored !== 2)
                throw new Error('Missing pinned window checks');
            if (guard && serial !== 10)
                throw new Error('Missing notice checks');
            print('Shell rejected both pinned overlaps');
            return;
        }
        if (hidden !== 2 || covered !== 2 || partial !== 2 || restored !== 6)
            throw new Error('Missing window transitions');
        print('Minimised and covered notice checks passed');
    } finally {
        queued?.stop();
        pending?.watch.stop?.();
        (pending?.hub ?? shared)?.stop();
        if (launcher && !launcher.is_closed())
            launcher.close_sync(null);
        if (listener)
            Gio.DBus.session.signal_unsubscribe(listener);
        child.get_stdin_pipe().close(null);
    }
}
