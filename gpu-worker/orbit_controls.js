// Loaded only by the offline WebKit probe, inside its private card.
function orbitControls(canvas, render) {
  const slider = document.createElement("input");
  slider.type = "range";
  slider.min = "-180";
  slider.max = "180";
  slider.value = "0";
  slider.setAttribute("aria-label", "Rotation in degrees");
  let queued = null;
  function requestView() {
    if (queued !== null) return;
    queued = requestAnimationFrame(() => {
      queued = null;
      if (canvas.isConnected) render(slider.valueAsNumber);
    });
  }
  slider.oninput = requestView;

  function button(label, angle) {
    const control = document.createElement("button");
    control.type = "button";
    control.className = "cc-action";
    control.textContent = label;
    control.onclick = () => {
      slider.valueAsNumber = angle;
      requestView();
    };
    return control;
  }
  const front = button("Front", 0);
  const back = button("Back", 180);
  const controls = document.createElement("footer");
  controls.className = "cc-actions";
  controls.append(front, slider, back);
  canvas.after(controls);
  function dispose() {
    front.onclick = back.onclick = slider.oninput = null;
    if (queued !== null) cancelAnimationFrame(queued);
    queued = null;
  }
  return { front, slider, back, dispose };
}

// Only valid for this fixed-size, static cloud. Keep both images in the
// card's WebGL context and release them before the probe returns.
function fixedViews(gl, render) {
  const { width, height } = gl.canvas;
  const views = new Map();
  function copy(target, frame) {
    gl.bindFramebuffer(target, frame);
    gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(target, null);
  }
  function show(angle) {
    if (angle !== 0 && angle !== 180) return render(angle);
    if (views.has(angle)) {
      // WebKit can clear a discarded drawing buffer on first use after
      // presentation. Initialise it before blitting or the copy can go black.
      gl.clear(gl.COLOR_BUFFER_BIT);
      return copy(gl.READ_FRAMEBUFFER, views.get(angle).frame);
    }

    render(angle);
    const frame = gl.createFramebuffer();
    const image = gl.createRenderbuffer();
    if (!frame || !image) {
      gl.deleteFramebuffer(frame);
      gl.deleteRenderbuffer(image);
      throw new Error("Could not allocate a preset");
    }
    gl.bindRenderbuffer(gl.RENDERBUFFER, image);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.RGBA8, width, height);
    gl.bindRenderbuffer(gl.RENDERBUFFER, null);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, frame);
    gl.framebufferRenderbuffer(gl.DRAW_FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, image);
    views.set(angle, { frame, image });
    copy(gl.DRAW_FRAMEBUFFER, frame);
  }
  function clear() {
    for (const { frame, image } of views.values()) {
      gl.deleteFramebuffer(frame);
      gl.deleteRenderbuffer(image);
      if (gl.isFramebuffer(frame) || gl.isRenderbuffer(image)) throw new Error("Preset survived cleanup");
    }
    views.clear();
  }
  return { show, clear };
}

async function checkControls(gl, draw, points, record) {
  const render = angle => draw(angle * Math.PI / 180, 1, points, true);
  const stats = { draws: 0, fresh: 0 };
  const views = fixedViews(gl, angle => {
    stats.fresh++;
    render(angle);
  });
  const controls = orbitControls(gl.canvas, angle => {
    stats.started = performance.now();
    stats.draws++;
    stats.last = angle;
    views.show(angle);
  });
  try {
    await exerciseControls(gl, points, record, render, views, controls, stats);
    controls.back.click();  // leave a frame pending at teardown
  } finally {
    controls.dispose();
    views.clear();
  }
  // The host masks the card later. Neither pending input nor new input
  // on the still visible controls may recreate a released preset.
  const before = stats.draws;
  await nextFrame();
  controls.front.click();
  controls.back.click();
  controls.slider.dispatchEvent(new Event("input"));
  await nextFrame();
  if (stats.draws !== before) throw new Error("Orbit drew after cleanup");
  if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("WebGL error");
}

const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));

async function exerciseControls(gl, points, record, render, views, controls, stats) {
  const canvas = gl.canvas;
  const { front, slider, back } = controls;
  const reference = new Uint8Array(canvas.width * canvas.height * 4);
  const actual = new Uint8Array(reference.length);
  const read = pixels => gl.readPixels(0, 0, canvas.width, canvas.height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
  const direct = [], queued = [];
  for (let i = 0; i < 35; i++) {
    const angle = (i % 30) * 12 - 180;
    const angles = [angle + 3, angle + 2, angle + 1, angle];
    // Alternate the order. Time rendering through readback in both cases,
    // excluding the wait for the animation callback.
    for (const batch of i % 2 ? [true, false] : [false, true]) {
      if (batch) {
        stats.draws = 0;
        for (const value of angles) {
          slider.valueAsNumber = value;
          slider.dispatchEvent(new Event("input"));
        }
        if (stats.draws) throw new Error("Rendered before the animation frame");
        await nextFrame();
        if (stats.draws !== 1 || stats.last !== angle) throw new Error("Orbit did not use the latest angle");
        read(actual);
        if (i >= 5) queued.push(performance.now() - stats.started);
      } else {
        await nextFrame();
        const start = performance.now();
        for (const value of angles) render(value);
        read(reference);
        if (i >= 5) direct.push(performance.now() - start);
      }
    }
    if (actual.some((byte, j) => byte !== reference[j])) throw new Error(`Orbit image mismatch at ${angle}°`);
  }
  record("Four draws + readback", points, direct);
  record("One draw + readback", points, queued);

  const baseline = [], first = [], repeat = [];
  const presets = [[front, 0, reference], [back, 180, new Uint8Array(reference.length)]];
  // Visit Front, Back, Front, Back. Both images must coexist and each
  // repeat must replace the opposite view without a new point draw.
  for (let i = 0; i < 18; i++) {
    views.clear();
    for (const mode of [baseline, first, repeat]) {
      for (const [button, angle, expected] of presets) {
        if (mode === baseline) {
          await nextFrame();
          const start = performance.now();
          render(angle);
          read(expected);
          if (i >= 3) baseline.push(performance.now() - start);
          continue;
        }
        // A no-op must not pass by leaving an earlier draw on screen.
        gl.clear(gl.COLOR_BUFFER_BIT);
        stats.draws = 0;
        const before = stats.fresh;
        button.click();
        await nextFrame();
        if (stats.draws !== 1 || stats.last !== angle || slider.valueAsNumber !== angle) throw new Error("Wrong preset");
        if (stats.fresh - before !== Number(mode === first)) throw new Error("Unexpected preset draw count");
        read(actual);
        if (i >= 3) mode.push(performance.now() - stats.started);
        if (actual.some((byte, j) => byte !== expected[j])) throw new Error("Preset image mismatch");
      }
    }
  }
  record("Preset redraw + readback", points, baseline);
  record("Preset first + readback", points, first);
  record("Preset repeat + readback", points, repeat);
  // Simulate removal with an outstanding request. Restore the original
  // contents afterwards so the host must still mask the whole card.
  stats.draws = 0;
  back.click();
  const card = canvas.closest("article[data-private=true]");
  const slot = card.parentNode;
  card.remove();
  await nextFrame();
  if (stats.draws) throw new Error("Drew a detached canvas");
  slot.append(card);
}
