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
  const count = 256 * pointRows;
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
  data.set([0, 0, -.5, .5, 0, 0, .5, .5, .5, 0, -0, .5, -.5, 0, 0, .5], count * 4);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 256, pointRows + 1, 0, gl.RGBA, gl.FLOAT, data);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
  const indices = gl.createBuffer();
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, count * Uint32Array.BYTES_PER_ELEMENT, gl.DYNAMIC_DRAW);
  const order = new Uint32Array(count);
  const depth = new Float32Array(data.length / 4);
  const bits = new Int32Array(depth.buffer);
  const rank = new Uint32Array(depth.length);
  const scratch = new Uint32Array(count);
  const offsets = new Uint32Array(256);
  function backToFront(start, n, c, s) {
    // Match the vertex shader. Higher clip z is farther from the viewer.
    for (let i = 0; i < n; i++) {
      const id = start + i;
      depth[id] = -s * data[4 * id] + c * data[4 * id + 2];
      // Positive depths come first in descending order. Negative ones
      // already increase in magnitude as unsigned bits. Both zeros map
      // to the same key, so equal depths retain their input order.
      const z = bits[id];
      rank[id] = z < 0 ? z : 0x80000000 - z;
      order[i] = id;
    }
    // Stable least-significant-byte passes. Four swaps end in order.
    let src = order, dst = scratch;
    for (let shift = 0; shift < 32; shift += 8) {
      offsets.fill(0);
      for (let i = 0; i < n; i++) offsets[(rank[src[i]] >>> shift) & 255]++;
      let total = 0;
      for (let i = 0; i < offsets.length; i++) {
        const size = offsets[i];
        offsets[i] = total;
        total += size;
      }
      for (let i = 0; i < n; i++) {
        const id = src[i];
        dst[offsets[(rank[id] >>> shift) & 255]++] = id;
      }
      const tmp = src;
      src = dst;
      dst = tmp;
    }
    return order.subarray(0, n);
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
    gl.drawElements(gl.POINTS, n, gl.UNSIGNED_INT, 0);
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
  // Project the last two markers onto the same depth (-0 and +0).
  const tied = backToFront(count + 2, 2, 1, 0);
  if (tied[0] !== count + 2 || tied[1] !== count + 3) throw new Error("Unstable tie");
  draw(0, 1, count - 1, true);
  if (sample(192)[2] < 180) throw new Error("No ellipsoid");

  const results = [];
  // Check all indices against a direct comparison sort, including ties.
  // Measure CPU work separately from the display's refresh interval.
  const reference = new Uint32Array(count - 1);
  function compare(c, s) {
    for (let id = 1; id < count; id++) {
      depth[id] = c * data[4 * id + 2] - s * data[4 * id];
      reference[id - 1] = id;
    }
    reference.sort((i, j) => depth[j] - depth[i]);
  }
  // Previous packed-key baseline, widened to fit both fixture sizes.
  // The largest fixture needs 17 ID bits. The full key is exact in Float64.
  const packed = new Float64Array(count - 1);
  const baseline = new Uint32Array(count - 1);
  function pack(c, s) {
    for (let id = 1; id < count; id++) {
      depth[id] = c * data[4 * id + 2] - s * data[4 * id];
      const z = bits[id];
      const key = z < 0 ? z & 0x7fffffff : -z;
      packed[id - 1] = key * 131072 + id;
    }
    packed.sort();
    for (let i = 0; i < packed.length; i++) baseline[i] = packed[i] & 0x1ffff;
  }
  function record(mode, points, times) {
    times.sort((a, b) => a - b);
    results.push({ mode, points, median: (times[14] + times[15]) / 2, p95: times[28] });
  }
  if (typeof checkControls === "function") {
    await checkControls(gl, draw, count - 1, record);
  } else {
    const timings = [[], []];
    for (let i = 0; i < 35; i++) {
      const a = i * Math.PI / 15;
      const c = Math.fround(Math.cos(a)), s = Math.fround(Math.sin(a));
      for (const method of i % 2 ? [0, 1] : [1, 0]) {
        const start = performance.now();
        for (let j = 0; j < 5; j++) {
          if (method === 0) pack(c, s);
          else backToFront(1, count - 1, c, s);
        }
        if (i >= 5) timings[method].push((performance.now() - start) / 5);
      }
      compare(c, s);
      if (reference.some((id, j) => order[j] !== id || baseline[j] !== id)) {
        throw new Error("Depth order mismatch");
      }
    }
    record("CPU packed", count - 1, timings[0]);
    record("CPU radix", count - 1, timings[1]);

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
  }
  gl.deleteBuffer(indices);
  gl.deleteTexture(texture);
  gl.deleteProgram(program);
  return JSON.stringify(results);
})();
