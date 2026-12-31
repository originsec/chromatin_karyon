import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, writeFile, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { init } from '@bokuweb/zstd-wasm';
import { build } from 'esbuild';
import { pack, slice } from './src/container.mjs';
import { concat, custom, targets, utf8 } from './src/wasm.mjs';

process.chdir(fileURLToPath(new URL('.', import.meta.url)));
const flags = ['--target', 'wasm32-unknown-unknown', '--release', '--emit', 'cdylib'];

async function compile() {
  const dir = await mkdtemp(join(tmpdir(), 'blood-moon-'));
  try {
    const dest = join(dir, 'physics.wasm');
    execFileSync('blood', ['build', ...flags, '-o', dest], {stdio: 'inherit'});
    return new Uint8Array(await readFile(dest));
  } finally {
    await rm(dir, {recursive: true, force: true});
  }
}

// This adapter recognizes this package's top-level exported functions. Keep
// attributes, whitespace, comments and the namespace for exact reconstruction.
async function assemble(wasm, source, manifest) {
  const declarations = [...source.matchAll(/^(?:@[^\n]*\n)+pub fn (\w+)\(([^)]*)\)(?: -> (\w+))? \{/gm)];
  const names = declarations.map(m => m[1]);
  const editable = declarations.filter(m => /^\w+: f64$/.test(m[2]) && m[3] === 'f64');
  const bodies = targets(wasm, editable.map(m => m[1]));
  const pieces = [await slice(source.slice(0, declarations[0].index))];
  const functions = declarations.map((match, i) => {
    const [, name, params, ret] = match;
    const text = source.slice(match.index, declarations[i+1]?.index);
    const body = text.slice(text.indexOf('{') + 1).replace(/\/\/.*/g, '');
    const calls_fns = names.filter(other => new RegExp('\\b' + other + '\\s*\\(').test(body));
    const metadata = {
      name, signature: match[0].split('\n').at(-1).slice(0, -2),
      params, ret: ret ?? '()', unsafe: false, inferred_effects: [], calls_fns
    };
    if (bodies.has(name)) Object.assign(metadata, {param: params.split(':')[0], wasm_body: bodies.get(name)});
    return {text, metadata};
  });
  for (const {text, metadata} of functions) {
    metadata.callers_fns = functions.filter(f => f.metadata.calls_fns.includes(metadata.name))
      .map(f => f.metadata.name);
    pieces.push(await slice(text, metadata));
  }
  const metadata = {
    module: /^namespace (\w+)/m.exec(source)[1],
    compiler: execFileSync('blood', ['--version'], {encoding: 'utf8'}).trim(),
    opt_flags: flags, manifest, patched: []
  };
  return {pieces,metadata};
}

// The visual host and its codec travel with the executable. No separate JS,
// CSS, Blood files or codec are needed by the page that loads the module.
async function webSections() {
  const bundle = await build({
    entryPoints:['web/app.mjs'], bundle:true, minify:true, write:false,
    platform:'browser', format:'esm', target:'es2022'
  });
  const script = bundle.outputFiles[0].text.replace(/<\/script/gi,'<\\/script');
  const style = await readFile('web/scene.css','utf8');
  const viewer = (await readFile('web/index.html','utf8'))
    .replace('/* STYLE */', () => style)
    .replace('/* SCRIPT */', () => script);
  const codec = await readFile('node_modules/@bokuweb/zstd-wasm/dist/web/zstd.wasm');
  return concat(custom('viewer',utf8.encode(viewer)), custom('zstd',codec),
    custom('notice',await readFile('NOTICE.txt')));
}

await init();
const wasm = await compile();
const {pieces,metadata} = await assemble(wasm, await readFile('main.blood','utf8'), await readFile('package.blood','utf8'));
const site = await pack(concat(wasm,await webSections()),pieces,metadata);
if (!WebAssembly.validate(site)) throw Error('Invalid compiled module');
await mkdir('dist', {recursive:true});
// Minimal build for non-browser hosts. Never fetched by the web demo.
await writeFile('dist/physics.wasm',await pack(wasm,pieces,metadata));
await writeFile('dist/blood-moon.wasm',site);
if (!process.argv.includes('--wasm-only')) {
  await writeFile('dist/index.html',await readFile('web/loader.html'));
}
console.log('Wrote dist/blood-moon.wasm (' + site.length + ' bytes)');
