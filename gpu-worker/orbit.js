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
    void main() {
      vec3 p = texelFetch(centres, ivec2(gl_VertexID % 256, gl_VertexID / 256), 0).xyz;
      gl_Position = vec4(dot(p.xz, orbit), p.y, dot(p.xz, vec2(-orbit.y, orbit.x)), 1.);
      gl_PointSize = 9.;
    }`);
  attach(gl.FRAGMENT_SHADER, `#version 300 es
    precision highp float;
    out vec4 colour;
    void main() {
      vec2 d = gl_PointCoord - .5;
      colour = vec4(.4, .7, 1., exp(-18. * dot(d, d)));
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
  const data = new Float32Array(count * 4);
  // One isolated marker, then a fixed ellipsoid sampled on a Fibonacci sphere.
  data.set([.5, 0, .25, 1]);
  for (let i = 1; i < count; i++) {
    const y = 1 - 2 * (i - .5) / (count - 1);
    const r = Math.sqrt(1 - y * y);
    const a = i * Math.PI * (3 - Math.sqrt(5));
    data.set([.55 * r * Math.cos(a), .85 * y, .34 * r * Math.sin(a), 1], 4 * i);
  }
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, 256, 64, 0, gl.RGBA, gl.FLOAT, data);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
  function draw(a, start, n) {
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.uniform2f(orbit, Math.cos(a), Math.sin(a));
    gl.drawArrays(gl.POINTS, start, n);
  }
  function blue(x) {
    const pixel = new Uint8Array(4);
    gl.readPixels(x, 192, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
    return pixel[2];
  }
  for (const [quarter, x] of [288, 240, 96, 144].entries()) {
    draw(quarter * Math.PI / 2, 0, 1);
    if (blue(x) < 180 || blue(384 - x) !== 0) throw new Error("Orbit readback failed");
  }
  draw(0, 1, count - 1);
  if (blue(192) < 180) throw new Error("No ellipsoid");

  const results = [];
  const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
  for (const n of [0, count - 1]) {
    const times = [];
    let last = await nextFrame();
    for (let i = 0; i < 35; i++) {
      draw(i * Math.PI / 15, 1, n);
      const now = await nextFrame();
      if (i >= 5) times.push(now - last);
      last = now;
    }
    if (gl.isContextLost() || gl.getError() !== gl.NO_ERROR) throw new Error("WebGL error");
    times.sort((a, b) => a - b);
    results.push({ points: n, median: (times[14] + times[15]) / 2, p95: times[28] });
  }
  gl.deleteTexture(texture);
  gl.deleteProgram(program);
  return JSON.stringify(results);
})();
