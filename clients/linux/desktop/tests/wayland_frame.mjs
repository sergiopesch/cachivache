// Test-only readback of one synthetic rectangle in a disposable Shell.
import Cogl from 'gi://Cogl';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';

// Copy synchronously inside after-paint. Asking the stage to paint
// again could hide a stale frame. Convert only the copy, in memory.
function copy(view, {x, y, width, height}, check) {
    const layout = view.layout;
    check(view.get_scale() === 1 && layout.x === 0 && layout.y === 0 &&
        x >= 0 && y >= 0 && x + width <= layout.width && y + height <= layout.height,
        'expected one unscaled fixture view');
    const source = view.get_framebuffer();
    const texture = Cogl.Texture2D.new_with_size(source.get_context(), width, height);
    const target = Cogl.Offscreen.new_with_texture(texture);
    target.allocate();
    check(source.blit(target, x, y, 0, 0, width, height), 'frame copy failed');
    return texture;
}

function pixels(texture) {
    const stream = Gio.MemoryOutputStream.new_resizable();
    return new Promise((resolve, reject) => {
        Shell.Screenshot.composite_to_stream(texture, 0, 0, texture.get_width(), texture.get_height(), 1,
            null, 0, 0, 1, stream, (_source, result) => {
                try {
                    const pixbuf = Shell.Screenshot.composite_to_stream_finish(result);
                    resolve(pixbuf.get_pixels());
                } catch (error) {
                    reject(error);
                } finally {
                    stream.close(null);
                }
            });
    });
}

export function watchFrame(rect, check, waitFor) {
    check(global.backend.is_headless() && global.display.get_n_monitors() === 1 &&
        GLib.getenv('WAYLAND_DISPLAY') === 'cv-target-test' &&
        GLib.getenv('GSETTINGS_BACKEND') === 'memory' &&
        rect.width === 320 && rect.height === 88, 'headless fixture required');
    let id, before, image, failure;

    function arm(ready = () => true) {
        image = null;
        id = global.stage.connect('after-paint', (_stage, view) => {
            if (!ready())
                return;
            global.stage.disconnect(id);
            id = 0;
            try {
                image = copy(view, rect, check);
            } catch (error) {
                failure = error;
            }
        });
    }

    async function sample() {
        if (id)
            global.stage.queue_redraw();
        await waitFor(() => !id, 'missing fixture paint');
        if (failure)
            throw failure;
        const data = await pixels(image);
        check(data.length === 4 * rect.width * rect.height, 'incomplete RGBA readback');
        return data;
    }

    return {
        arm,
        async baseline() {
            arm();
            before = await sample();
        },
        async visible() {
            arm();
            const shown = await sample();
            // Require the fixture's blue fill and near-white lettering at
            // previously different pixels. An empty read must never pass.
            let fill = 0, ink = 0;
            for (let i = 0; i < shown.length; i += 4) {
                if (shown[i] === before[i] && shown[i + 1] === before[i + 1] && shown[i + 2] === before[i + 2])
                    continue;
                if (shown[i] === 24 && shown[i + 1] === 51 && shown[i + 2] === 69)
                    fill++;
                if (shown[i] > 230 && shown[i + 1] > 230 && shown[i + 2] > 230)
                    ink++;
            }
            check(fill > rect.width * rect.height / 2 && ink > 50, 'missing visible fixture pixels');
        },
        async retired(member) {
            const hidden = await sample();
            check(hidden.every((v, i) => v === before[i]),
                'first frame after ' + member + ' differs from baseline');
            print('Frame check passed for ' + member + '.');
        },
        close() {
            if (id)
                global.stage.disconnect(id);
        },
    };
}
