// Blood owns each integration step. The host supplies initial conditions,
// pointer impulses, a fixed timestep and new dust at the edge of the scene.
export const dt = 1 / 120;
export const count = 4096;
const tau = Math.PI * 2;

export async function instantiate(container) {
  const {instance} = await WebAssembly.instantiate(container.bytes);
  const api = instance.exports;
  api.__wasm_call_ctors?.();
  const ptr = api.blood_alloc(count*32, 16) >>> 0;
  if (!ptr) throw Error('Could not allocate particle memory.');
  const state = new Float64Array(api.memory.buffer, ptr, count*4);
  return {api, state, step: (x,y) => api.tick(ptr, state.length, x, y, dt)};
}

export class Orbit {
  age = new Float32Array(count);
  center = [0,0];
  target = [0,0];
  time = 0;
  seed = 1547;
  rand() {
    this.seed = Math.imul(1664525, this.seed) + 1013904223 >>> 0;
    return this.seed / 4294967296;
  }
  swap(next) {
    // Copy at commit time, after compilation. No rewind if animation continued.
    if (this.engine) next.state.set(this.engine.state);
    this.launchGravity ??= next.api.gravity;
    this.engine = next;
  }
  reset() {
    this.time = 0;
    this.seed = 1547;
    this.center = [0,0];
    this.target = [0,0];
    for (let i=0; i<count; ++i) this.spawn(i, true);
  }
  spawn(i, initial = false) {
    const a = tau * this.rand(), u = this.rand();
    let radius;
    if (u<0.37) radius = 1.89 + (this.rand()+this.rand()-1)*0.21;
    else if (u<0.65) radius = 2.75 + (this.rand()+this.rand()-1)*0.16;
    else if (u<0.77) radius = 3.55 + (this.rand()-0.5)*0.06;
    else radius = 1.31 + this.rand()*2.82;
    // Use the same launch speed for every version, including repulsive fields.
    const v = Math.sqrt(Math.abs(this.launchGravity(radius))*radius) * (0.988 + this.rand()*0.024);
    const c=Math.cos(a), s=Math.sin(a), k=i*4, p=this.engine.state;
    p[k] = c*radius + this.center[0];
    p[k+1] = s*radius + this.center[1];
    p[k+2] = -s*v;
    p[k+3] = c*v;
    this.age[i] = initial ? 1+this.rand()*14 : 0;
  }
  step() {
    this.time += dt;
    for (let a=0; a<2; a++) this.center[a] += (this.target[a]-this.center[a])*0.075;
    const [x,y] = this.center, p=this.engine.state;
    this.engine.step(x,y);
    for (let i=0; i<count; i++) {
      const k = i*4, u=p[k]-x, v=p[k+1]-y;
      // Bound even a user-entered singularity to a single particle.
      this.age[i] += dt;
      if (!(u*u+v*v < 64) || this.age[i] > 19) this.spawn(i);
    }
  }
  scatter(x,y) {
    const p = this.engine.state;
    for (let i=0; i<p.length; i+=4) {
      const dx=p[i]-x, dy=p[i+1]-y;
      const push = 10 / (dx*dx + dy*dy + 0.65);
      p[i+2] += dx*push;
      p[i+3] += dy*push;
    }
  }
}
