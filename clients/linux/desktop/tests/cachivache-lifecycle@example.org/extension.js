// Test only. The private automation runner supplies the binding for
// its own GTK child. Never start an app or adopt an existing owner.
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

export default class LifecycleFixture extends Extension {
    enable() {
        this.session = this.bindSession();
    }

    disable() {
        const session = this.session;
        this.session = null;
        session?.disable();
    }
}
