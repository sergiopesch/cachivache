// No Shell, session bus or window required.
import {matchesResultsWindow} from '../shell/target.mjs';

const Meta = {WindowClientType: {WAYLAND: 1}, WindowType: {NORMAL: 0}};
const peer = {sender: ':1.15', owner: ':1.15', pid: 170, statusId: 2};
const path = '/io/github/sergiopesch/Cachivache';
const view = {
    get_client_type: () => 1,
    get_window_type: () => 0,
    get_transient_for: () => null,
    get_pid: () => 170,
    get_gtk_unique_bus_name: () => ':1.15',
    get_gtk_application_id: () => 'io.github.sergiopesch.Cachivache',
    get_gtk_application_object_path: () => path,
    get_gtk_window_object_path: () => path + '/window/2',
    get_title() { throw new Error('no title inspection'); },
};

function check(ok, reason) {
    if (!ok)
        throw new Error(reason);
}

check(matchesResultsWindow(Meta, view, peer), 'shared status window');
for (const change of [
    {sender: ':1.16'}, {owner: ':1.16'}, {pid: 171}, {pid: 0}, {pid: '170'},
    {statusId: 1}, {statusId: '2'}, {statusId: null}, {statusId: 2.5},
]) {
    check(!matchesResultsWindow(Meta, view, {...peer, ...change}), 'invalid peer');
}
for (const [method, value] of Object.entries({
    get_client_type: 0,
    get_window_type: 1,
    get_transient_for: view,
    get_pid: 0,
    get_gtk_unique_bus_name: ':1.20',
    get_gtk_application_id: 'org.example.Other',
    get_gtk_application_object_path: '/org/example/Other',
    get_gtk_window_object_path: path + '/window/1',
})) {
    for (const replacement of [() => value, () => undefined, () => { throw new Error('gone'); }])
        check(!matchesResultsWindow(Meta, {...view, [method]: replacement}, peer), method);
}
for (const sender of [null, '', 'io.github.sergiopesch.Cachivache']) {
    const w = {...view, get_gtk_unique_bus_name: () => sender};
    check(!matchesResultsWindow(Meta, w, {...peer, sender, owner: sender}), 'missing unique sender');
}
check(!matchesResultsWindow({}, view, peer), 'missing API');
console.log('Results window identity checks passed.');
