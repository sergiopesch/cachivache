// Synthetic step E probe, evaluated only by bench_viewer.py in a fresh stage.
return (async () => {
  "use strict";
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 384;
  document.querySelector("#focus article[data-private=true]").replaceChildren(canvas);
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false });
  if (!gl) throw new Error("No WebGL 2 context");

  const program = gl.createProgram();
  function attach(type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  attach(gl.VERTEX_SHADER, `#version 300 es
    uniform highp sampler2D centres;
    uniform vec2 orbit;
    out vec4 tint;
    void main() {
      vec4 p = texelFetch(centres, ivec2(gl_VertexID % 256, gl_VertexID / 256), 0);
      tint = vec4(.4 + p.z, .7, 1., p.w);
      if (p.w < 1.) {
        tint.rgb = gl_VertexID % 2 == 0 ? vec3(1., 0., 0.) : vec3(0., 0., 1.);
      }
      gl_Position = vec4(dot(p.xz, orbit), p.y, dot(p.xz, vec2(-orbit.y, orbit.x)), 1.);
      gl_PointSize = 9.;
    }`);
  attach(gl.FRAGMENT_SHADER, `#version 300 es
    precision highp float;
    in vec4 tint;
    out vec4 colour;
    void main() {
      vec2 d = gl_PointCoord - .5;
      colour = vec4(tint.rgb, tint.a * exp(-18. * dot(d, d)));
    }`);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
  gl.useProgram(program);
  const orbit = gl.getUniformLocation(program, "orbit");
  const texture = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  const count = 256 * 64;
  const data = new Float32Array((count + 256) * 4);
  // One isolated marker, then a fixed ellipsoid sampled on a Fibonacci sphere.
  data.set([.5, 0, .25, 1]);
  for (let i = 1; i < count; i++) {
    const y = 1 - 2 * (i - .5) / (count - 1);
    const r = Math.sqrt(1 - y * y);
    const a = i * Math.PI * (3 - Math.sqrt(5));
    data.set([.55 * r * Math.cos(a), .85 * y, .34 * r * Math.sin(a), 1], 4 * i);
  }
  // Two half-opacity pairs in the extra row, one for each orbit axis.
  data.set([0, 0, -.5, .5, 0, 0, .5, .5, .5, 0, 0, .5, -.5, 0, 0, .5], count * 4);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 256, 65, 0, gl.RGBA, gl.FLOAT, data);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
  const indices = gl.createBuffer();
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, count * Uint16Array.BYTES_PER_ELEMENT, gl.DYNAMIC_DRAW);
  const order = new Uint16Array(count);
  const depth = new Float32Array(data.length / 4);
  const bits = new Int32Array(depth.buffer);
  const keys = new Float64Array(count);
  function backToFront(start, n, c, s) {
    // Match the vertex shader. Higher clip z is farther from the viewer.
    for (let i = 0; i < n; i++) {
      const id = start + i;
      depth[id] = -s * data[4 * id] + c * data[4 * id + 2];
      // Float32 magnitude bits increase with absolute depth. Negate
      // positive depths for descending order, treating both zeros alike.
      const z = bits[id];
      const rank = z < 0 ? z & 0x7fffffff : -z;
      // 31 magnitude bits plus the 16-bit ID fit exactly in a JS number.
      keys[i] = rank * 65536 + id;
    }
    const sortedKeys = keys.subarray(0, n);
    sortedKeys.sort();
    const ids = order.subarray(0, n);
    for (let i = 0; i < n; i++) ids[i] = sortedKeys[i] & 0xffff;
    return ids;
  }
  function draw(a, start, n, sorted = false) {
    const c = Math.fround(Math.cos(a)), s = Math.fround(Math.sin(a));
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform2f(orbit, c, s);
    if (!sorted) {
      gl.drawArrays(gl.POINTS, start, n);
      return;
    }
    gl.bufferSubData(gl.ELEMENT_ARRAY_BUFFER, 0, backToFront(start, n, c, s));
    gl.drawElements(gl.POINTS, n, gl.UNSIGNED_SHORT, 0);
  }
  function sample(x) {
    const pixel = new Uint8Array(4);
    gl.readPixels(x, 192, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
    return pixel;
  }
  for (const [quarter, x] of [288, 240, 96, 144].entries()) {
    draw(quarter * Math.PI / 2, 0, 1);
    if (sample(x)[2] < 180 || sample(384 - x)[2] !== 0) throw new Error("Orbit readback failed");
  }
  for (let quarter = 0; quarter < 4; quarter++) {
    draw(quarter * Math.PI / 2, count + (quarter % 2) * 2, 2, true);
    const [red, , blue] = sample(192);
    const [near, far] = quarter < 2 ? [red, blue] : [blue, red];
    // Both colours must contribute and the nearer point must dominate.
    if (far < 40 || near < far + 25) throw new Error(`Bad overlap at turn ${quarter}: ${red}, ${blue}`);
  }
  draw(0, 1, count - 1, true);
  if (sample(192)[2] < 180) throw new Error("No ellipsoid");

  const results = [];
  // Check all indices against a direct comparison sort, including ties.
  // Measure CPU work separately from the display's refresh interval.
  const reference = new Uint16Array(count - 1);
  function compare(c, s) {
    for (let id = 1; id < count; id++) {
      depth[id] = c * data[4 * id + 2] - s * data[4 * id];
      reference[id - 1] = id;
    }
    return reference.sort((i, j) => depth[j] - depth[i]);
  }
  function record(mode, points, times) {
    times.sort((a, b) => a - b);
    results.push({ mode, points, median: (times[14] + times[15]) / 2, p95: times[28] });
  }
  const timings = [[], []];
  for (let i = 0; i < 35; i++) {
    const a = i * Math.PI / 15;
    const c = Math.fround(Math.cos(a)), s = Math.fround(Math.sin(a));
    for (const method of i % 2 ? [0, 1] : [1, 0]) {
      const start = performance.now();
      for (let j = 0; j < 5; j++) {
        if (method === 0) compare(c, s);
        else backToFront(1, count - 1, c, s);
      }
      if (i >= 5) timings[method].push((performance.now() - start) / 5);
    }
    if (reference.some((id, j) => order[j] !== id)) throw new Error("Depth order mismatch");
  }
  record("CPU comparison", count - 1, timings[0]);
  record("CPU packed", count - 1, timings[1]);

  const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
  for (const [mode, n] of [["clear", 0], ["unsorted", count - 1], ["sorted", count - 1]]) {
    const times = [];
    let last = await nextFrame();
    for (let i = 0; i < 35; i++) {
      draw(i * Math.PI / 15, 1, n, mode === "sorted");
      const now = await nextFrame();
      if (i >= 5) times.push(now - last);
      last = now;
    }
    if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("WebGL error");
    record(mode, n, times);
  }
  gl.deleteBuffer(indices);
  gl.deleteTexture(texture);
  gl.deleteProgram(program);
  return JSON.stringify(results);
})();
