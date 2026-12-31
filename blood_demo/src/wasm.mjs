// Only the import-free, statically linked ABI produced by this Blood build.
// Body indices are discovered from the export shims, never hard-coded.
export const utf8 = new TextEncoder();
export const decode = b => new TextDecoder('utf-8', { fatal: true }).decode(b);
export const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);

export function concat(...parts) {
  const result = new Uint8Array(parts.reduce((n, b) => n + b.length, 0));
  let i = 0;
  for (const part of parts) {
    result.set(part, i);
    i += part.length;
  }
  return result;
}

export function leb(n) {
  const bytes = [];
  do {
    const b = n & 127;
    n >>>= 7;
    bytes.push(n ? b | 128 : b);
  } while (n);
  return bytes;
}

const sized = b => concat(leb(b.length), b);
export const custom = (name, bytes) => concat([0], sized(concat(sized(utf8.encode(name)), bytes)));

class Reader {
  pos = 0;
  constructor(bytes) { this.bytes = bytes; }
  take(n) {
    const start = this.pos;
    this.pos += n;
    if (this.pos > this.bytes.length) throw Error('Truncated WebAssembly data');
    return this.bytes.subarray(start, this.pos);
  }
  byte() { return this.take(1)[0]; }
  u32() {
    let result = 0;
    for (let i = 0; i <= 28; i += 7) {
      const b = this.byte();
      if (i === 28 && b > 15) break;
      result |= (b & 127) << i;
      if (b < 128) return result >>> 0;
    }
    throw Error('Invalid WebAssembly integer');
  }
  chunk() { return this.take(this.u32()); }
  name() { return decode(this.chunk()); }
  get done() { return this.pos === this.bytes.length; }
}

export function sections(bytes) {
  const reader = new Reader(bytes);
  if (!same(reader.take(8), [0,97,115,109,1,0,0,0])) throw Error('Expected a WebAssembly module');
  const parts = [];
  while (!reader.done) {
    const start = reader.pos;
    const id = reader.byte();
    const payload = new Reader(reader.chunk());
    const name = id === 0 ? payload.name() : null;
    parts.push({ id, name, start, end: reader.pos, data: payload.bytes.subarray(payload.pos) });
  }
  return parts;
}

function code(bytes) {
  const parts = sections(bytes);
  if (parts.some(s => s.id === 2)) throw Error('Expected an import-free module');
  const section = parts.find(s => s.id === 10);
  const r = new Reader(section.data);
  const bodies = [];
  for (let n = r.u32(); n; n--) bodies.push(r.chunk());
  if (!r.done) throw Error('Trailing Wasm code');
  return { section, bodies, parts };
}

export function targets(bytes, names) {
  const { bodies, parts } = code(bytes);
  const r = new Reader(parts.find(s => s.id === 7).data);
  const bindings = new Map();
  for (let n = r.u32(); n; n--) {
    const name = r.name(), kind = r.byte(), index = r.u32();
    if (kind === 0) bindings.set(name, index);
  }
  const result = new Map();
  for (const name of names) {
    if (!bindings.has(name)) throw Error('Missing Blood export ' + name);
    const shim = new Reader(bodies[bindings.get(name)]);
    // No locals, local.get 0, call <implementation>, end.
    const error = Error('Unexpected Blood export wrapper for ' + name);
    if (shim.u32() !== 0 || shim.byte() !== 0x20 || shim.u32() !== 0 || shim.byte() !== 0x10) throw error;
    const target = shim.u32();
    if (!bodies[target] || shim.byte() !== 0x0b || !shim.done) throw error;
    result.set(name, target);
  }
  if (new Set(result.values()).size !== names.length) throw Error('Aliased Blood function bodies');
  return result;
}

export function replaceBody(bytes, index, body) {
  const { section, bodies } = code(bytes);
  if (!bodies[index]) throw Error('Invalid function index');
  bodies[index] = body;
  const payload = concat(leb(bodies.length), ...bodies.map(sized));
  return concat(bytes.subarray(0, section.start), [10], sized(payload), bytes.subarray(section.end));
}
