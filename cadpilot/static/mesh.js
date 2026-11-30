const vertexSource = `
attribute vec3 position;
attribute vec3 normal;
uniform mat3 rotation;
uniform vec2 magnification;
varying vec3 surfaceNormal;
varying vec3 surfacePosition;
void main() {
  vec3 point = rotation * position;
  surfaceNormal = rotation * normal;
  surfacePosition = point;
  gl_Position = vec4(point.xy * magnification, -point.z * 0.36, 1.0);
}
`;
const fragmentSource = `
precision mediump float;
varying vec3 surfaceNormal;
varying vec3 surfacePosition;
void main() {
  vec3 n = normalize(surfaceNormal);
  if (!gl_FrontFacing) n = -n;
  float key = max(dot(n, normalize(vec3(-0.52, 0.69, 0.59))), 0.0);
  float fill = max(dot(n, normalize(vec3(0.68, -0.28, 0.39))), 0.0);
  float shine = pow(max(dot(n, normalize(vec3(-0.20, 0.25, 0.88))), 0.0), 10.0);
  float edge = pow(1.0 - abs(n.z), 2.0);
  vec3 blue = mix(vec3(0.19, 0.34, 0.52), vec3(0.69, 0.82, 0.94), 0.77 * key + 0.16 * fill);
  gl_FragColor = vec4(blue + 0.19 * shine + 0.09 * edge + 0.03 * surfacePosition.y, 1.0);
}
`;

function shader(gl, type, source) {
  const compiled = gl.createShader(type);
  gl.shaderSource(compiled, source);
  gl.compileShader(compiled);
  if (!gl.getShaderParameter(compiled, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(compiled));
  return compiled;
}

export class MeshView {
  constructor(canvas) {
    this.canvas = canvas;
    this.gl = canvas.getContext("webgl", { antialias: true, alpha: true });
    if (!this.gl) return;
    const gl = this.gl;
    this.program = gl.createProgram();
    gl.attachShader(this.program, shader(gl, gl.VERTEX_SHADER, vertexSource));
    gl.attachShader(this.program, shader(gl, gl.FRAGMENT_SHADER, fragmentSource));
    gl.linkProgram(this.program);
    if (!gl.getProgramParameter(this.program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(this.program));
    this.positions = gl.createBuffer();
    this.normals = gl.createBuffer();
    this.positionIndex = gl.getAttribLocation(this.program, "position");
    this.normalIndex = gl.getAttribLocation(this.program, "normal");
    this.rotationSlot = gl.getUniformLocation(this.program, "rotation");
    this.zoomSlot = gl.getUniformLocation(this.program, "magnification");
    this.axis = canvas.parentElement.querySelector(".axis");
    this.count = 0;
    this.reset();
    new ResizeObserver(() => this.draw()).observe(canvas);
    canvas.addEventListener("pointerdown", (event) => {
      if (!this.count) return;
      this.drag = { id: event.pointerId, x: event.clientX, y: event.clientY };
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", (event) => {
      if (this.drag?.id !== event.pointerId) return;
      this.yaw += (event.clientX - this.drag.x) * 0.012;
      this.pitch += (event.clientY - this.drag.y) * 0.012;
      this.drag.x = event.clientX;
      this.drag.y = event.clientY;
      this.draw();
    });
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
      canvas.addEventListener(name, (event) => {
        if (this.drag?.id === event.pointerId) this.drag = null;
      });
    }
    canvas.addEventListener("wheel", (event) => {
      if (!this.count) return;
      event.preventDefault();
      this.rescale(Math.exp(-event.deltaY * 0.002));
    }, { passive: false });
    canvas.addEventListener("keydown", (event) => {
      if (!this.count) return;
      const moves = { ArrowLeft: [-0.15, 0], ArrowRight: [0.15, 0], ArrowUp: [0, -0.15], ArrowDown: [0, 0.15] };
      if (moves[event.key]) {
        event.preventDefault();
        this.yaw += moves[event.key][0];
        this.pitch += moves[event.key][1];
        this.draw();
      } else if (event.key === "+" || event.key === "-" || event.key === "=") {
        event.preventDefault();
        this.rescale(event.key === "-" ? 0.9 : 1.1);
      }
    });
  }

  reset() {
    this.yaw = -0.68;
    this.pitch = -0.85;
    this.zoom = 0.77;
    this.draw();
  }

  rescale(ratio) {
    this.zoom = Math.max(0.35, Math.min(2.5, this.zoom * ratio));
    this.draw();
  }

  clear() {
    this.count = 0;
    this.draw();
  }

  setMesh(buffer) {
    if (!this.gl || !buffer || !buffer.byteLength || buffer.byteLength % 36 !== 0) return false;
    const points = new Float32Array(buffer);
    const normals = new Float32Array(points.length);
    for (let i = 0; i < points.length; i += 9) {
      const ax = points[i + 3] - points[i], ay = points[i + 4] - points[i + 1], az = points[i + 5] - points[i + 2];
      const bx = points[i + 6] - points[i], by = points[i + 7] - points[i + 1], bz = points[i + 8] - points[i + 2];
      const x = ay * bz - az * by, y = az * bx - ax * bz, z = ax * by - ay * bx;
      const length = Math.hypot(x, y, z) || 1;
      for (let vertex = i; vertex < i + 9; vertex += 3) {
        normals[vertex] = x / length;
        normals[vertex + 1] = y / length;
        normals[vertex + 2] = z / length;
      }
    }
    const gl = this.gl;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.positions);
    gl.bufferData(gl.ARRAY_BUFFER, points, gl.STATIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.normals);
    gl.bufferData(gl.ARRAY_BUFFER, normals, gl.STATIC_DRAW);
    this.count = points.length / 3;
    this.reset();
    return true;
  }

  draw() {
    const { gl, canvas } = this;
    if (!gl || !canvas.clientWidth || !canvas.clientHeight) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.round(canvas.clientWidth * ratio);
    const height = Math.round(canvas.clientHeight * ratio);
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    gl.viewport(0, 0, width, height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    if (!this.count) {
      if (this.axis) this.axis.style.visibility = "hidden";
      return;
    }
    gl.enable(gl.DEPTH_TEST);
    gl.useProgram(this.program);
    for (const [buffer, index] of [[this.positions, this.positionIndex], [this.normals, this.normalIndex]]) {
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.enableVertexAttribArray(index);
      gl.vertexAttribPointer(index, 3, gl.FLOAT, false, 0, 0);
    }
    const cx = Math.cos(this.pitch), sx = Math.sin(this.pitch);
    const cz = Math.cos(this.yaw), sz = Math.sin(this.yaw);
    const rotation = [cz, cx * sz, sx * sz, -sz, cx * cz, sx * cz, 0, -sx, cx];
    gl.uniformMatrix3fv(this.rotationSlot, false, rotation);
    const side = Math.min(width, height);
    gl.uniform2f(this.zoomSlot, this.zoom * side / width, this.zoom * side / height);
    gl.drawArrays(gl.TRIANGLES, 0, this.count);
    if (this.axis) {
      this.axis.style.visibility = "visible";
      for (let i = 0; i < 3; i++) {
        const endX = 32 + rotation[3 * i] * 19;
        const endY = 27 - rotation[3 * i + 1] * 19;
        const line = this.axis.querySelectorAll("line")[i];
        const text = this.axis.querySelectorAll("text")[i];
        line.setAttribute("x2", endX);
        line.setAttribute("y2", endY);
        text.setAttribute("x", endX + (endX < 32 ? -8 : 3));
        text.setAttribute("y", endY + (endY > 27 ? 8 : -2));
      }
    }
  }
}
