// Test only. The private automation runner supplies the binding for
// its own GTK child. Never start an app or adopt an existing owner.
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

export default class LifecycleFixture extends Extension {
    enable() {
        this.session = this.bindSession();
    }

    listen(sender, receive) {
        if (!this.session?.revealPath || this.subscription)
            throw new Error('expected one verified binding');
        this.subscription = Gio.DBus.session.signal_subscribe(sender, 'org.example.CachivacheTest',
            null, null, null, Gio.DBusSignalFlags.NO_MATCH_RULE, receive);
    }

    disable() {
        const session = this.session;
        this.session = null;
        try {
            if (this.subscription)
                Gio.DBus.session.signal_unsubscribe(this.subscription);
        } finally {
            this.subscription = null;
            session?.disable();
        }
    }
}
