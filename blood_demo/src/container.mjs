import { compress, decompress } from '@bokuweb/zstd-wasm';
import { concat, custom, decode, replaceBody, same, sections, utf8 } from './wasm.mjs';
import { compileExpression } from './expression.mjs';

export const json = obj => utf8.encode(JSON.stringify(obj));
export async function sha(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return Array.from(digest, x => x.toString(16).padStart(2, '0')).join('');
}

export function sourceHash(source) {
  const normalized = source.replace(/\/\/[^\n]*/g, '').split('\n')
    .map(s => s.trim().replace(/\s+/g, ' ')).filter(Boolean).join('\n');
  return sha(utf8.encode(normalized));
}

export function root(index) {
  const functions = index.functions.map(f => [f.name, f.hash]).sort();
  return sha(json({ preamble_sha256: index.preamble_slice.hash, functions }));
}

export async function slice(source, metadata = {}) {
  const raw = utf8.encode(source);
  const frame = compress(raw, 12);
  const entry = { ...metadata, hash: await sourceHash(source), raw_sha256: await sha(raw),
    raw_len: raw.length, ast_zstd_len: frame.length };
  return { entry, frame };
}

export async function pack(wasm, pieces, build) {
  let offset = 0;
  const [preamble_slice, ...functions] = pieces.map(({entry, frame}) => {
    const placed = { ...entry, ast_offset: offset };
    offset += frame.length;
    return placed;
  });
  const ast = concat(...pieces.map(p => p.frame));
  const identity = { format: 'chromatin-1', language: 'blood', module: build.module,
    merkle_root: await root({preamble_slice, functions}) };
  const index = { ...identity, preamble_slice, order: functions.map(f => f.name), functions };
  const idx = json(index);
  const prov = json({ ...identity, ...build, target_arch: 'wasm32-unknown-unknown',
    num_fns: functions.length, ast_embedded: true,
    ast_raw_bytes: pieces.reduce((n, p) => n + p.entry.raw_len, 0),
    ast_zstd_bytes: ast.length, wasm_sha256: await sha(wasm),
    idx_sha256: await sha(idx), ast_sha256: await sha(ast) });
  return concat(wasm, custom('idx', idx), custom('ast', ast), custom('prov', prov));
}

export const maxFileSize = 512 * 1024;
const invalid = () => Error('Expected an intact Blood Moon .wasm file from this build.');
const entries = index => [index.preamble_slice, ...index.functions];

export async function read(bytes) {
  if (bytes.length > maxFileSize) throw invalid();
  const parts = sections(bytes);
  const [idx, ast, prov] = parts.slice(-3);
  if (idx?.name !== 'idx' || ast.name !== 'ast' || prov.name !== 'prov' ||
      parts.slice(0, -3).some(s => ['idx', 'ast', 'prov'].includes(s.name))) throw invalid();
  const wasm = bytes.subarray(0, idx.start);
  const index = JSON.parse(decode(idx.data));
  const info = JSON.parse(decode(prov.data));
  if (index.format !== 'chromatin-1' || index.language !== 'blood' ||
      index.module !== info.module || info.language !== index.language || info.format !== index.format ||
      info.wasm_sha256 !== await sha(wasm) || info.idx_sha256 !== await sha(idx.data) ||
      info.ast_sha256 !== await sha(ast.data) || info.merkle_root !== index.merkle_root ||
      index.merkle_root !== await root(index)) throw invalid();
  let pos = 0;
  for (const f of entries(index)) {
    if (pos !== f.ast_offset || !Number.isInteger(f.ast_zstd_len) || f.ast_zstd_len < 9 ||
        !Number.isInteger(f.raw_len) || f.raw_len < 1 || f.raw_len > 16384) throw invalid();
    pos += f.ast_zstd_len;
  }
  if (pos !== ast.data.length) throw invalid();
  const frame = f => ast.data.subarray(f.ast_offset, f.ast_offset + f.ast_zstd_len);
  const get = name => {
    const fn = index.functions.find(f => f.name === name);
    if (!fn) throw Error('Unknown function');
    return fn;
  };
  // No frame is decompressed until requested. These digests detect corruption,
  // not authorship. See reopen() for the additional checks on dropped files.
  async function unfold(name = null, trace) {
    const entry = name === null ? index.preamble_slice : get(name);
    trace?.('idx', 'Find ' + name + ' · ' + (entry.callers_fns.length
      ? 'called by ' + entry.callers_fns.join(', ') : 'calls ' + entry.calls_fns.join(', ')));
    const data = frame(entry);
    // Only accept the bounded single-segment frames emitted by our codec.
    // Check the claimed size before asking the codec to allocate memory.
    if (!same(data.subarray(0, 4), [0x28,0xb5,0x2f,0xfd]) || ![0x20,0x60].includes(data[4])) throw invalid();
    const length = data[4] === 0x20 ? data[5] : 256 + data[5] + data[6] * 256;
    if (length !== entry.raw_len) throw invalid();
    const raw = decompress(data);
    trace?.('ast', 'Unfold ' + name + ' · Zstandard frame at offset ' + entry.ast_offset);
    const source = decode(raw);
    if (raw.length !== length || await sha(raw) !== entry.raw_sha256 ||
        await sourceHash(source) !== entry.hash || !same(compress(raw, 12), data)) throw invalid();
    trace?.('verify', 'Source SHA-256 matches ' + entry.raw_sha256.slice(0,12) + '…');
    return source;
  }
  return { bytes, wasm, index, info, get, frame, unfold };
}

export const bodyOf = source => source.slice(source.indexOf('{') + 1, source.lastIndexOf('}')).trim();

// Undo the package's single indentation level without trimming user whitespace.
export function expressionOf(source) {
  return source.slice(source.indexOf('{')+1, source.lastIndexOf('}'))
    .replace(/^\n    /,'').replace(/\n$/,'').replace(/\n    /g,'\n');
}

// A live patch keeps all sibling Zstandard frames and all unrelated Wasm bodies.
export async function patch(container, name, expression, trace) {
  const { index, info, frame } = container;
  const f = container.get(name);
  if (!Number.isInteger(f.wasm_body)) throw Error('This function is read-only.');
  const body = compileExpression(expression, f.param);
  const wasm = replaceBody(container.wasm, f.wasm_body, body);
  trace?.('compile', 'Browser Blood subset → replace Wasm function #' + f.wasm_body + ' (' + name + ')');
  const old = await container.unfold(name);
  const source = old.slice(0, old.indexOf('{') + 1) + '\n    ' +
    expression.replace(/\n/g, '\n    ') + '\n' + old.slice(old.lastIndexOf('}'));
  const updated = await slice(source, f);
  trace?.('ast', 'Recompress ' + name + ' · reuse the other ' + (index.functions.length - 1) + ' functions');
  const pieces = entries(index).map(entry => entry === f ? updated : { entry, frame: frame(entry) });
  const patched = Array.from(new Set([...info.patched, name])).sort();
  const bytes = await pack(wasm, pieces, {
    module: info.module, compiler: info.compiler, opt_flags: info.opt_flags, manifest: info.manifest,
    patched, patch_compiler: 'Blood Moon f64 expression compiler'
  });
  const next = await read(bytes);
  trace?.('idx', 'Update offsets and hashes · ' + name + ' → ' + updated.entry.hash.slice(0,12) + '…');
  trace?.('prov', 'Check module root ' + next.info.merkle_root.slice(0,12) + '… and section digests');
  return next;
}

// Files are untrusted. Rebuild edits against the known original, compare all
// bytes, and only ever instantiate our own result. Never run an uploaded body.
export async function reopen(original, bytes) {
  const uploaded = await read(bytes);
  let rebuilt = original;
  const allowed = original.index.functions.filter(f => Number.isInteger(f.wasm_body)).map(f => f.name);
  const names = uploaded.info.patched;
  if (!Array.isArray(names) || names.length > allowed.length) throw invalid();
  for (const name of names) {
    if (!allowed.includes(name)) throw invalid();
    const expression = expressionOf(await uploaded.unfold(name));
    rebuilt = await patch(rebuilt, name, expression);
  }
  if (!same(rebuilt.bytes, bytes)) throw invalid();
  return rebuilt;
}
