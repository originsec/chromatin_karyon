// A deterministic height field, lit twice and printed through a halftone screen.
// We only compute the surface on resize. The foreground orbit is drawn over it.
export function random(seed) {
  return () => ((seed = Math.imul(1664525, seed) + 1013904223 >>> 0) / 4294967296);
}

const clamp = x => Math.min(1, Math.max(0, x));
const mix = (a, b, k) => a + (b - a) * k;
const smooth = t => t * t * (3 - 2 * t);

export function moon(canvas, n, dotPitch) {
  const rand = random(10032);
  canvas.width = canvas.height = n;
  const c = canvas.getContext('2d');
  const image = c.createImageData(n,n);
  const heights = new Float32Array(n*n);
  const albedo = new Float32Array(n*n);
  const grid = Float32Array.from({length: 65536}, rand);
  function noise(x, y) {
    const ix = Math.floor(x), iy = Math.floor(y);
    const t = smooth(x-ix), s = smooth(y-iy);
    const i = (iy * 257 + ix) & 65535;
    return mix(mix(grid[i], grid[(i+1)&65535], t),
      mix(grid[(i+257)&65535], grid[(i+258)&65535], t), s);
  }

  const R = n/2;
  for (let y=0; y<n; y++) for (let x=0; x<n; x++) {
    const i = y*n+x, u = x/n, v = y/n;
    let h = 0, freq = 6, a = 0.038;
    for (let k=0; k<6; k++) {
      h += a * (noise(u*freq, v*freq) - 0.5);
      freq *= 2.1;
      a *= 0.53;
    }
    heights[i] = h;
    const maria = noise(u*4.9 + 230 + h*12, v*4.9 + h*20);
    albedo[i] = 0.98 - 0.56 * smooth(clamp((maria - 0.46) * 5.6)) + h*6;
  }

  function crater(u, v, radius) {
    // Ellipses shorten toward the limb in the radial direction.
    const size = radius*R, dist = Math.hypot(u,v) || 1;
    const ca = u/dist, sa = v/dist;
    const aspect = Math.sqrt(Math.max(0.035, 1 - dist*dist));
    const cx = (u+1)*R, cy = (v+1)*R, extent = 1.46*size;
    for (let y=Math.max(0, Math.floor(cy-extent)); y<Math.min(n, cy+extent); y++) {
      for (let x=Math.max(0, Math.floor(cx-extent)); x<Math.min(n, cx+extent); x++) {
        const i = y*n+x, dx=(x-cx)/size, dy=(y-cy)/size;
        const d = Math.hypot((dx*ca + dy*sa)/aspect, dy*ca - dx*sa);
        if (d > 1.44) continue;
        const rim = Math.exp(-((d-0.92)**2)*31);
        heights[i] += radius*(0.12*rim - 0.28*clamp(1-d*d) + 0.065*Math.exp(-d*d*36));
        albedo[i] *= 1 + 0.35*rim - 0.35*clamp(1-d);
      }
    }
  }
  for (const p of [[-0.50,0.19,0.20],[0.41,-0.31,0.16],[-0.18,-0.57,0.13],
    [0.09,0.51,0.17],[0.64,0.17,0.12],[-0.79,-0.25,0.137]]) crater(...p);
  for (let j=0; j<820; j++) {
    const angle = rand()*Math.PI*2, r = Math.sqrt(rand());
    crater(r*Math.cos(angle), r*Math.sin(angle), 0.007 + 0.093*rand()**7);
  }

  const pitch = Math.PI*2 / dotPitch;
  for (let y=0; y<n; y++) for (let x=0; x<n; x++) {
    const i = y*n+x, u=(x+0.5)/R-1, v=(y+0.5)/R-1;
    const r2 = u*u+v*v;
    if (r2>1) continue;
    const z = Math.sqrt(1-r2);
    const dx = ((heights[i+1] ?? 0)-(heights[i-1] ?? 0))*R/2;
    const dy = ((heights[i+n] ?? 0)-(heights[i-n] ?? 0))*R/2;
    const nx = u - z*dx*1.4, ny = v - z*dy*1.4;
    const light = (-0.56*nx-0.67*ny+0.49*z) / Math.hypot(nx,ny,z);
    const rim = Math.pow(r2, 14);
    const red = clamp((0.44*nx + 0.66*ny - 0.2*z)*0.53 + rim*0.6);
    const value = clamp(0.035 + 0.99 * albedo[i]*Math.pow(clamp(light+0.06),0.73) + rim*clamp(light));
    const screen = (Math.cos((x*0.86+y*0.51)*pitch)+Math.cos((y*0.86-x*0.51)*pitch))*0.235;
    const ink = smooth(clamp((value - 0.5 + screen + (rand()-0.5)*0.25)*6+0.5));
    const tone = value*0.28 + ink*0.72;
    const glow = red*(0.40+0.55*rand()+0.2*screen);
    const k = 4*i;
    image.data[k] = 10 + 244*tone + 240*glow;
    image.data[k+1] = 8 + 239*tone + 15*glow;
    image.data[k+2] = 10 + 221*tone + 35*glow;
    image.data[k+3] = 255*clamp((1-r2)*R*0.66);
  }
  c.putImageData(image,0,0);
  return canvas;
}
