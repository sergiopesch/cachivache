// Test only. The private automation runner supplies the binding for
// its own GTK child. Never start an app or adopt an existing owner.
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

export default class LifecycleFixture extends Extension {
    enable() {
        this.session = this.bindSession(() => {
            const id = this.subscription;
            this.subscription = null;
            if (id)
                Gio.DBus.session.signal_unsubscribe(id);
        });
    }

    listen(sender, receive) {
        if (!this.session?.revealPath || this.subscription)
            throw new Error('expected one verified binding');
        const session = this.session;
        this.sender = sender;
        this.subscription = Gio.DBus.session.signal_subscribe(sender, 'org.example.CachivacheTest',
            null, null, null, Gio.DBusSignalFlags.NO_MATCH_RULE,
            (bus, source, path, iface, member, payload) => {
                if (member !== 'Check') {
                    receive(bus, source, path, iface, member, payload);
                    return;
                }
                if (this.session === session && session.revealPath === path &&
                    payload.get_type_string() === '(s)')
                    bus.emit_signal(sender, path, iface, 'Ready', payload);
            });
    }

    disable() {
        const session = this.session;
        const sender = this.sender;
        const path = session?.revealPath;
        this.session = null;
        this.sender = null;
        try {
            session?.disable();
        } finally {
            // Only an explicitly disabled, still verified binding has a path.
            if (sender && path)
                Gio.DBus.session.emit_signal(sender, path, 'org.example.CachivacheTest', 'Disable', null);
        }
    }
}
