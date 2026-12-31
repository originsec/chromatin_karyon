// The pinned codec's in-memory initializer accepts embedded bytes directly.
// Its public URL-based init() would start a second fetch.
import { initialize } from '../node_modules/@bokuweb/zstd-wasm/dist/web/module.js';
import { sections } from '../src/wasm.mjs';
import { expressionOf, patch, read } from '../src/container.mjs';
import { count, dt, instantiate, Orbit } from '../src/orbit.mjs';
import { diagram } from './unfold.mjs';
import { Sky } from './sky.mjs';

const $ = id => document.getElementById(id);
const canvas = $('scene'), expr = $('expr');
const visualize = diagram($('unfold'),expr);
const orbit = new Orbit();
const sky = new Sky(canvas, (w,h) => Object.assign(document.createElement('canvas'), {width:w, height:h}), orbit);
// Shortcuts transform the unfolded body. No function sources live in the UI.
const shortcuts = {
  gravity: ['Reverse gravity', -1],
  spin: ['Spin faster', 50],
  drag: ['Slow the dust', 100]
};
const samples = new Map();
const help = {
  gravity:'r is the distance to the moon in lunar radii. Positive values pull inward.',
  spin:'r is the distance to the moon. Spin accelerates particles along their orbit.',
  drag:'v is one velocity component. Drag slows motion along that axis.'
};
let original, current, selected = 'gravity', applied;
const history = [];
const drafts = new Map();

function status(message='', error=false) {
  expr.setAttribute('aria-invalid',String(error));
  $('status').dataset.error = error;
  $('status').textContent = message;
}

function fit() {
  expr.style.height = 'auto';
  expr.style.height = expr.scrollHeight + 'px';
}

function record(stage, detail) {
  const label = document.createElement('dt');
  label.textContent = stage;
  const line = document.createElement('dd');
  line.style.animationDelay = $('events').childElementCount*18 + 'ms';
  line.textContent = detail;
  $('events').append(label,line);
}

function beginTrace() {
  $('events').replaceChildren();
  $('toolchain').textContent = current.info.compiler.split(' (')[0] + ' → Wasm';
  $('trace').hidden=false;
}

function showSignature(source) {
  const [,signature] = source.split('pub fn ');
  const line = signature.slice(0,signature.indexOf('{') + 1);
  const keyword = document.createElement('b');
  keyword.textContent='pub fn ';
  $('signature').replaceChildren(keyword);
  for(const text of line.split(/(f64|->)/)) {
    if(text==='f64' || text==='->') {
      const type=document.createElement('em');
      type.textContent=text;
      $('signature').append(type);
    } else $('signature').append(text);
  }
}

// Each asynchronous operation belongs to one revision. A new keystroke,
// switch, reset or undo invalidates earlier work before it can swap engines.
let revision=0, timer, composing=false, lastTyped=0;
function invalidate() {
  clearTimeout(timer);
  return ++revision;
}

function controls() {
  const changed = expr.value !== applied;
  if (changed) drafts.set(selected, expr.value);
  else drafts.delete(selected);
  document.querySelectorAll('.node').forEach(b => b.classList.toggle('dirty', drafts.has(b.dataset.name)));
  const restore = samples.get(selected)?.after === applied;
  $('sample').textContent = restore ? 'Restore ' + selected : shortcuts[selected][0];
  $('sample').disabled = changed;
  $('undo').hidden = !changed && history.length===0;
  fit();
  return changed;
}

function preview(direction='typing') {
  const token=invalidate();
  const changed=controls();
  if (!changed && expr.getAttribute('aria-invalid')==='true') {
    beginTrace();
    record('run','Continue with the last valid ' + selected + ' expression');
  }
  status();
  visualize(current,current.get(selected),changed,direction);
  if (composing || !changed) return;
  const code=expr.value;
  timer=setTimeout(()=>commit(code,token,'typing'),200);
}

async function select(name) {
  const token = invalidate();
  lastTyped=0;
  const file = current;
  const logs=[];
  const src = await file.unfold(name,(...row)=>logs.push(row));
  if (token!==revision) return;
  selected=name;
  beginTrace();
  logs.forEach(row=>record(...row));
  showSource(file, name, src);
}

function showSource(file,name,src) {
  composing=false;
  status();
  const fn = file.get(name);
  const editable = Number.isInteger(fn.wasm_body);
  $('view').hidden = editable;
  $('editable').hidden = !editable;
  document.querySelectorAll('.node').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.name === name)));
  const active = file.get('tick').calls_fns.indexOf(name);
  document.querySelectorAll('[data-link]').forEach((link,i) => link.classList.toggle('active', active < 0 || i===active));
  if (editable) {
    showSignature(src);
    applied = expressionOf(src);
    expr.value = drafts.get(name) ?? applied;
    expr.setAttribute('aria-label', 'Edit ' + name + ' in Blood');
    expr.title = help[name];
    preview('out');
  } else {
    $('source').textContent = src.trimEnd();
    visualize(file,fn);
  }
}

function checkForces(engine,file) {
  for (const name of file.get('tick').calls_fns) {
    const inputs = [0.01,0.5,1,1.5,2,3,4,8];
    if (name === 'drag') inputs.push(0,...inputs.map(v=>-v));
    for (const x of inputs) {
      if (!Number.isFinite(engine.api[name](x))) throw Error(name + ' is undefined at ' + x + '. Try a nonzero denominator.');
    }
  }
}

async function commit(code,token,mode) {
  const name=selected;
  const logs=[];
  try {
    const next=await patch(current,name,code,(...row)=>logs.push(row));
    if (token!==revision) return;
    const engine=await instantiate(next);
    if (token!==revision) return;
    checkForces(engine,next);

    // A typing burst is a single undo step. Shortcuts always get their own.
    const now=performance.now();
    if (mode!=='typing' || !lastTyped || now-lastTyped>850) {
      history.push({file:current,name});
      if (history.length>12) history.shift();
    }
    lastTyped=mode==='typing'?now:0;
    current=next;
    orbit.swap(engine);
    if (mode==='sample') {
      if (samples.get(name)?.after!==applied) samples.set(name,{before:applied,after:code});
      expr.value=code;
    }
    // Never assign to the textarea on a live compile. This preserves the
    // selection, native undo stack, caret position and in-progress whitespace.
    applied=code;
    controls();
    status();
    beginTrace();
    logs.forEach(row=>record(...row));
    record('run','Swap Wasm instance · keep positions and velocities of ' + count.toLocaleString('en-US') + ' particles');
    visualize(current,current.get(name),false,'in');
    sky.draw();
  } catch (error) {
    if (token!==revision) return;
    beginTrace();
    record('stop','Keep the running module unchanged');
    status(error.message,true);
  }
}

async function restore(reset) {
  const token=invalidate();
  lastTyped=0;
  if (!reset && drafts.has(selected)) {
    expr.value=applied;
    preview();
    return;
  }
  const entry=reset?{file:original,name:selected}:history.at(-1);
  if (!entry) return;
  const {file,name}=entry;
  const [engine,src]=await Promise.all([instantiate(file),file.unfold(name)]);
  if (token!==revision) return;
  if (reset) {
    drafts.clear();
    samples.clear();
    history.length=0;
  } else {
    history.pop();
    drafts.delete(name);
  }
  current=file;
  selected=name;
  orbit.swap(engine);
  if (reset) orbit.reset();
  beginTrace();
  record(reset?'reset':'undo','Restore module ' + file.index.merkle_root.slice(0,12));
  record('run',reset?'Restart original orbit':'Restore previous forces · keep particle state');
  showSource(file,name,src);
  sky.draw();
}

let playing = !matchMedia('(prefers-reduced-motion: reduce)').matches;
let visible = false, frame, last=0, remainder=0;
function animate(now) {
  const elapsed = Math.max(0, Math.min(0.065,(now - (last||now))/1000));
  last=now;
  remainder+=elapsed;
  while (remainder>=dt) { orbit.step(); remainder-=dt; }
  sky.draw();
  frame=requestAnimationFrame(animate);
}
function playback() {
  cancelAnimationFrame(frame);
  last=0;
  $('playIcon').setAttribute('d',playing?'M5 3v10M11 3v10':'M4 2l9 6-9 6Z');
  $('play').querySelector('span').textContent=playing?'Pause':'Play';
  $('play').setAttribute('aria-label',playing?'Pause simulation':'Play simulation');
  if (playing && visible && !document.hidden) frame=requestAnimationFrame(animate);
}

function interaction() {
  $('play').onclick=()=>{ playing=!playing; playback(); };
  new IntersectionObserver(([entry])=>{ visible=entry.isIntersecting; playback(); }).observe(canvas);
  document.addEventListener('visibilitychange',playback);
  const resize = () => {
    sky.resize(canvas.clientWidth,canvas.clientHeight, Math.max(1, Math.min(2,devicePixelRatio)));
    fit();
  };
  resize();
  new ResizeObserver(resize).observe(canvas);
  let start;
  const point = e => {
    const rect = canvas.getBoundingClientRect();
    return sky.world((e.clientX-rect.left)/rect.width,(e.clientY-rect.top)/rect.height);
  };
  function move(x,y) {
    orbit.target=[Math.max(-2.7,Math.min(2.7,x)), Math.max(-3.0,Math.min(3.0,y))];
    if (!playing) { orbit.center = [...orbit.target]; sky.draw(); }
  }
  canvas.onpointerdown=e=>{
    if (!e.isPrimary || e.button!==0) return;
    canvas.setPointerCapture(e.pointerId);
    start = {x:e.clientX,y:e.clientY};
    canvas.classList.add('hold');
  };
  canvas.onpointermove=e=>{
    if (!start || !e.isPrimary) return;
    start.drag ||= Math.hypot(e.clientX-start.x,e.clientY-start.y)>4;
    if (start.drag) move(...point(e));
  };
  const release = () => { start=null; orbit.target=[0,0]; canvas.classList.remove('hold'); };
  canvas.onpointerup=e=>{
    if (!e.isPrimary) return;
    if (start && !start.drag) orbit.scatter(...point(e));
    release();
  };
  canvas.onpointercancel=release;
  canvas.onkeydown=e=>{
    const [x,y]=orbit.target;
    switch (e.key) {
      case ' ': orbit.scatter(...orbit.center); break;
      case 'ArrowLeft': move(x-0.3,y); break;
      case 'ArrowRight': move(x+0.3,y); break;
      case 'ArrowUp': move(x,y-0.4); break;
      case 'ArrowDown': move(x,y+0.4); break;
      default:return;
    }
    e.preventDefault();
  };
}

async function boot() {
  if (!globalThis.crypto?.subtle) throw Error('Open on localhost or HTTPS to check the file.');
  const encoded = $('container').textContent;
  $('container').remove();
  const bytes = Uint8Array.fromBase64
    ? Uint8Array.fromBase64(encoded)
    : Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
  current=original=await read(bytes);
  const codec = sections(current.wasm).find(part=>part.name==='zstd');
  if (!codec) throw Error('Missing embedded Zstandard codec.');
  await initialize(async()=>codec.data);
  orbit.swap(await instantiate(current));
  orbit.reset();

  for (const name of current.get('tick').calls_fns) {
    const button=document.createElement('button');
    button.className='node';
    button.textContent=button.dataset.name=name;
    button.title=help[name];
    $('leaves').append(button);
  }
  document.querySelectorAll('.node').forEach(b => b.onclick=()=>{status(); select(b.dataset.name);});
  $('workbench').hidden=false;
  await select(selected);
  $('loading').hidden=true;
  for (const id of ['reset','play']) $(id).disabled=false;
  interaction();
  playback();
  expr.addEventListener('compositionstart',()=>{ composing=true; invalidate(); });
  expr.addEventListener('compositionend',()=>{ composing=false; preview(); });
  expr.oninput=e=>{
    if (e.isComposing) composing=true;
    preview();
  };
  $('sample').onclick=()=>{
    const [,scale]=shortcuts[selected];
    const previous=samples.get(selected);
    const code=previous?.after===applied ? previous.before
      : (scale===-1 ? '-' : scale.toFixed(1)+' * ') + '('+applied+')';
    commit(code,invalidate(),'sample');
  };
  $('undo').onclick=()=>restore(false);
  $('reset').onclick=()=>restore(true);
}

boot().catch(error=>{ $('loading').textContent=error.message; });
