// Private Shell session only. Never accept app content or publish a bus API.
import Clutter from 'gi://Clutter';
import Meta from 'gi://Meta';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {planShellSurface} from '../shell/snapshot.mjs';
import {createReuseGuard} from '../shell/withdrawal.mjs';

export async function checkSurface(other, check, waitFor) {
    const context = {};
    const observe = () => ({stable: true, context});
    const size = {width: 320, height: 88};
    const label = new St.Label({
        text: 'Weather   14 °C', reactive: false, can_focus: false,
        opacity: 0, clip_to_allocation: true,
        style: 'background-color: #183345; color: white; border-radius: 18px; padding: 20px; font-size: 22px;',
    });
    let stop, paint, focusChanged = false;
    const focus = global.stage.connect('notify::key-focus', () => { focusChanged = true; });
    let withdrawals = 0, visible = false, overlap = false, exposed = false, clear = false;
    try {
        const plan = planShellSurface(global, Main, [size], observe(), label);
        check(plan, 'no room for the test surface');
        const {x, y, width, height} = plan.rect;
        label.set_position(x, y);
        label.set_size(width, height);
        Main.uiGroup.add_child(label);
        await waitFor(() => label.has_allocation(), 'no allocation while transparent');
        const arm = createReuseGuard(global.stage, () => {
            withdrawals++;
            label.set_opacity(0);
            label.hide();
        });
        stop = arm(context, plan, observe);
        check(stop, 'surface did not fit before reveal');
        paint = global.stage.connect('paint-view', () => {
            const b = other.get_buffer_rect();
            const intersects = x < b.x + b.width && b.x < x + width &&
                y < b.y + b.height && b.y < y + height;
            if (intersects)
                overlap = true;
            else if (overlap)
                clear = true;
            if (overlap && (label.is_mapped() || label.get_paint_opacity() !== 0))
                exposed = true;
            if (!overlap && label.is_mapped() && label.get_paint_opacity() === 255)
                visible = true;
        });
        label.set_opacity(255);
        await waitFor(() => visible, 'surface never appeared');
        const picked = global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE,
            x + width / 2, y + height / 2);
        check(!withdrawals && picked !== label && !(picked && label.contains(picked)),
            'surface intercepted the pointer or withdrew too soon');
        // Only the fixture moves its own synthetic blocker.
        other.move_frame(false, x, y);
        await waitFor(() => overlap, 'no overlapping paint');
        check(withdrawals === 1 && !exposed, 'surface visible on overlap');
        other.move_frame(false, 120, 180);
        await waitFor(() => clear, 'no clear paint after overlap');
        check(!exposed && withdrawals === 1 && !plan.revalidate(observe()),
            'surface revived after withdrawal');

        // Even a fresh request must be refused on a full desktop.
        const workspace = global.workspace_manager.get_active_workspace();
        const area = workspace.get_work_area_for_monitor(other.get_monitor());
        other.maximize(Meta.MaximizeFlags.BOTH);
        await waitFor(() => {
            const frame = other.get_frame_rect();
            return frame.x === area.x && frame.y === area.y &&
                frame.width === area.width && frame.height === area.height;
        }, 'fixture did not fill the work area');
        check(!planShellSurface(global, Main, [size], {stable: true, context: {}}, label),
            'accepted a surface over a maximized window');
        print('Refusal check passed. Maximized blocker left no room.');
    } finally {
        if (paint)
            global.stage.disconnect(paint);
        stop?.();
        label.destroy();
        global.stage.disconnect(focus);
    }
    check(!focusChanged, 'Shell key focus changed');
}
