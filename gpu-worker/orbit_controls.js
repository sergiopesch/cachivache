// Loaded only by the offline WebKit probe, inside its private card.
function orbitControls(canvas, render) {
  const slider = document.createElement("input");
  slider.type = "range";
  slider.min = "-180";
  slider.max = "180";
  slider.value = "0";
  slider.setAttribute("aria-label", "Rotation in degrees");
  let queued = false;
  function requestView() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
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
  return { front, slider, back };
}

async function checkControls(gl, draw, points, record) {
  const canvas = gl.canvas;
  const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const render = angle => draw(angle * Math.PI / 180, 1, points, true);
  let draws = 0, started, last;
  const { front, slider, back } = orbitControls(canvas, angle => {
    started = performance.now();
    draws++;
    last = angle;
    render(angle);
  });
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
        draws = 0;
        for (const value of angles) {
          slider.valueAsNumber = value;
          slider.dispatchEvent(new Event("input"));
        }
        if (draws) throw new Error("Rendered before the animation frame");
        await nextFrame();
        if (draws !== 1 || last !== angle) throw new Error("Orbit did not use the latest angle");
        read(actual);
        if (i >= 5) queued.push(performance.now() - started);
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

  for (const [button, angle] of [[back, 180], [front, 0]]) {
    draws = 0;
    button.click();
    await nextFrame();
    if (draws !== 1 || last !== angle || slider.valueAsNumber !== angle) throw new Error("Wrong preset");
    read(actual);
    render(angle);
    read(reference);
    if (actual.some((byte, j) => byte !== reference[j])) throw new Error("Preset image mismatch");
  }
  // Simulate removal with an outstanding request. Restore the original
  // contents afterwards so the host must still mask the whole card.
  draws = 0;
  back.click();
  const card = canvas.closest("article[data-private=true]");
  const slot = card.parentNode;
  card.remove();
  await nextFrame();
  if (draws) throw new Error("Drew a detached canvas");
  slot.append(card);
  if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("WebGL error");
}
