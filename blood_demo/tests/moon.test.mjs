import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { init } from '@bokuweb/zstd-wasm';
import { read, patch, reopen, bodyOf, expressionOf } from '../src/container.mjs';
import { compileExpression, parseExpression } from '../src/expression.mjs';
import { instantiate, Orbit } from '../src/orbit.mjs';
import { concat, custom, sections } from '../src/wasm.mjs';

await init();
const original = await read(new Uint8Array(await readFile('dist/blood-moon.wasm')));
async function source(file) {
  return (await Promise.all([null,...file.index.order].map(name => file.unfold(name)))).join('');
}

test('the three custom sections reconstruct the original Blood package',async()=>{
  const module = await WebAssembly.compile(original.bytes);
  for (const key of ['idx','ast','prov']) {
    assert.equal(WebAssembly.Module.customSections(module,key).length,1);
  }
  assert.deepEqual(WebAssembly.Module.imports(module),[]);
  assert.equal(await source(original),await readFile('main.blood','utf8'));
  assert.equal(original.info.manifest,await readFile('package.blood','utf8'));
  assert.deepEqual(original.get('tick').calls_fns,['gravity','spin','drag']);
  assert.deepEqual(original.get('gravity').callers_fns,['tick']);
  const [clean,packed] = await Promise.all([instantiate({bytes:original.wasm}),instantiate(original)]);
  assert.equal(clean.api.memory.buffer.byteLength,packed.api.memory.buffer.byteLength);
});

test('a single edit changes the native tick, preserving particles and sibling frames',async()=>{
  const edited = await patch(original,'gravity','-12.0 / (r * r + 0.2)');
  assert.notEqual(original.info.merkle_root, edited.info.merkle_root);
  for(const name of ['spin','drag','tick']) {
    assert.deepEqual(edited.frame(edited.get(name)),original.frame(original.get(name)));
  }
  const orbit = new Orbit();
  orbit.swap(await instantiate(original));
  orbit.reset();
  orbit.engine.state.set([2,0,0,0]);
  const start = orbit.engine.state.slice();
  orbit.step();
  assert.ok(orbit.engine.state[0] < 2);
  const midway = orbit.engine.state.slice();
  orbit.swap(await instantiate(edited));
  assert.deepEqual(orbit.engine.state,midway);
  orbit.engine.state.set(start);
  orbit.step();
  assert.ok(orbit.engine.state[0] > 2);
});

test('saved files round trip multiple revisions, including multiline expressions',async()=>{
  let file = await patch(original,'spin','-0.1 * r');
  const expr='if r < 2.0 {\n    3.6\n} else {\n    -1.0\n}';
  file = await patch(file,'gravity',expr);
  file = await patch(file,'spin','r / 10.0');
  const second = await reopen(original,file.bytes);
  assert.deepEqual(second.bytes,file.bytes);
  const {api} = await instantiate(second);
  assert.equal(api.gravity(1),3.6);
  assert.equal(api.gravity(2),-1);
  assert.equal(api.spin(3),0.3);
  assert.equal(bodyOf(await second.unfold('spin')),'r / 10.0');
});

test('invalid syntax, oversized edits and corrupted sections are refused',async()=>{
  for (const text of ['', '1', 'Math.pow(r)', 'r /', 'x - r', 'r => 1.0', 'r ; 0.0', '1.0'.repeat(1025)]) {
    assert.throws(()=>compileExpression(text,'r'));
  }
  await assert.rejects(patch(original,'tick','0.0'));
  const bytes=original.bytes;
  for (const s of sections(bytes).filter(s=>s.id===10 || ['idx','ast','prov'].includes(s.name))) {
    const bad=bytes.slice();
    bad[s.end-1]^=1;
    await assert.rejects(reopen(original,bad));
  }
  await assert.rejects(reopen(original,concat(bytes,custom('prov',new Uint8Array()))));
  await assert.rejects(reopen(original,bytes.slice(0,-3)));
});

test('a file with different code and valid self-reported digests cannot be imported',async()=>{
  const other = await patch(original,'drag','-0.5 * v');
  const forged=await patch(other,'gravity','r * r');
  // The exact same revisions are reproducible. Dropping one from the list
  // leaves a valid module with a digest, but the replay check must reject it.
  const parts=sections(forged.bytes);
  const prov=parts.at(-1);
  const info={...forged.info,patched:['gravity']};
  const altered=concat(forged.bytes.subarray(0,prov.start),custom('prov',new TextEncoder().encode(JSON.stringify(info))));
  assert.ok(WebAssembly.validate(altered));
  await read(altered);
  await assert.rejects(reopen(original,altered));
});

test('browser-compiled edits agree with the Blood release compiler',async()=>{
  const dir=await mkdtemp(join(tmpdir(),'blood-moon-compare-'));
  try {
    const groups=[
      ['-12.0 / (r * r + 0.2)','2.0 / (1.0 + r)','0.8 * v'],
      ['if r < 2.7 { -1.2 } else { std.f64.sqrt(r) }','std.f64.ceil(r) - r','std.f64.abs(v) / 4.0'],
      ['std.f64.floor(r) + 0.5 * r','if r >= 1.0 { r } else { -r }','v * (1.0 - v) + 2.0']
    ];
    for(const expressions of groups){
      let file=original;
      const names=original.get('tick').calls_fns;
      for(const [i,name] of names.entries()) file=await patch(file,name,expressions[i]);
      await writeFile(join(dir,'package.blood'),file.info.manifest);
      await writeFile(join(dir,'main.blood'),await source(file));
      execFileSync('blood',['build','--target','wasm32-unknown-unknown','--release','--emit','cdylib','-o','native.wasm'],{cwd:dir});
      const official=await instantiate({bytes:await readFile(join(dir,'native.wasm'))});
      const live=await instantiate(file);
      for(const name of names) for(const x of [0,0.001,1.15,2.7,2.8,3.999,9.5]){
        assert.equal(live.api[name](x),official.api[name](x));
      }
      const orbits=[official,live].map(e=>{
        const o=new Orbit(); o.swap(e); o.reset();
        for(let i=0;i<30;i++) o.step();
        return o.engine.state;
      });
      assert.deepEqual(...orbits);
    }
  }finally{await rm(dir,{recursive:true,force:true});}
});

test('the displayed tree follows compiler precedence and preserves expression spans',()=>{
  const input='-12.0 / (r * r + 0.2)';
  const root=parseExpression(input,'r');
  const [negative,denominator]=root.children;
  assert.equal(root.label,'/');
  assert.equal(negative.opcode,0x9a);
  assert.equal(input.slice(denominator.start,denominator.end),'(r * r + 0.2)');
  assert.equal(denominator.label,'+');
  const [product,offset]=denominator.children;
  assert.equal(product.label,'*');
  assert.deepEqual(product.children.map(n=>n.label),['r','r']);
  assert.equal(input.slice(product.start,product.end),'r * r');
  assert.equal(offset.label,'0.2');
  const branch=parseExpression('if r < 2.0 { 3.0 } else { std.f64.sqrt(r) }','r');
  assert.deepEqual(branch.children.map(n=>n.label),['<','3.0','std.f64.sqrt']);
  assert.equal(parseExpression('r / 2.0 / 3.0','r').children[0].label,'/');
});

test('one module carries the viewer, codec, notices and only copy of the Blood source',async()=>{
  const core=await read(new Uint8Array(await readFile('dist/physics.wasm')));
  const module=await WebAssembly.compile(original.bytes);
  const edited=await patch(original,'gravity','-12.0 / (r * r + 0.2)');
  const changed=await WebAssembly.compile(edited.bytes);
  const payload={};
  for(const name of ['viewer','zstd','notice']){
    const sections=WebAssembly.Module.customSections(module,name);
    assert.equal(sections.length,1);
    assert.deepEqual(WebAssembly.Module.customSections(changed,name),sections);
    payload[name]=sections[0];
  }
  const viewer=new TextDecoder().decode(payload.viewer);
  assert.equal(viewer.split('__BLOOD_MOON_WASM__').length,2);
  assert.doesNotMatch(viewer,/<script[^>]* src=|<link[^>]* href=/i);
  assert.ok(WebAssembly.validate(payload.zstd));
  assert.equal(new TextDecoder().decode(payload.notice),await readFile('NOTICE.txt','utf8'));
  assert.deepEqual(core.index,original.index);
  for(const name of original.index.order){
    const text=await original.unfold(name);
    assert.equal(viewer.includes(bodyOf(text)),false);
    assert.equal(await core.unfold(name),text);
  }
  const ast=sections(original.bytes).find(s=>s.name==='ast');
  const stripped=concat(original.bytes.subarray(0,ast.start),original.bytes.subarray(ast.end));
  assert.ok(WebAssembly.validate(stripped));
  await assert.rejects(read(stripped));
});

test('live edits preserve whitespace and prefixes through repacking and replay', async()=>{
  const typed='   -2.0 * (r + 0.05)  ' + '\n  ';
  const edited=await patch(original,'spin',typed);
  const reopened=await reopen(original,edited.bytes);
  assert.equal(expressionOf(await reopened.unfold('spin')),typed);
  assert.equal((await instantiate(reopened)).api.spin(2),-4.1);
  const wrapped=await patch(edited,'spin','50.0 * (' + typed + ')');
  assert.equal((await instantiate(wrapped)).api.spin(2),50 * -4.1);
});
