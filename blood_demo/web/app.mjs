import { init } from '@bokuweb/zstd-wasm';
import { bodyOf, patch, read } from '../src/container.mjs';
import { count, dt, instantiate, Orbit } from '../src/orbit.mjs';
import { diagram } from './unfold.mjs';
import { Sky } from './sky.mjs';

const $ = id => document.getElementById(id);
const canvas = $('scene'), expr = $('expr');
const visualize = diagram($('unfold'),expr);
const orbit = new Orbit();
const sky = new Sky(canvas, (w,h) => Object.assign(document.createElement('canvas'), {width:w, height:h}), orbit);
const samples = {
  gravity: ['Reverse gravity'],
  spin: ['Spin faster', '2.0 / (1.0 + r)'],
  drag: ['Slow the dust', '0.8 * v']
};
const help = {
  gravity:'r is the distance to the moon in lunar radii. Positive values pull inward.',
  spin:'r is the distance to the moon. Spin accelerates particles along their orbit.',
  drag:'v is one velocity component. Drag slows motion along that axis.'
};
let original, current, selected = 'gravity', applied;
const history = [];
const drafts = new Map();

function status(message='', error=false) {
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

function changes() {
  const changed = expr.value.trim() !== applied;
  $('apply').disabled = !changed;
  if (changed) drafts.set(selected, expr.value);
  else drafts.delete(selected);
  document.querySelectorAll('.node').forEach(b => b.classList.toggle('dirty', drafts.has(b.dataset.name)));
  fit();
}

async function select(name, append=false) {
  const file = current;
  selected = name;
  if (!append) beginTrace();
  const log = (key, text) => {
    if (file === current && name === selected) record(key,text);
  };
  const src = await file.unfold(name, append ? undefined : log);
  if (file !== current || name !== selected) return;
  const fn = file.get(name);
  const editable = Number.isInteger(fn.wasm_body);
  $('view').hidden = editable;
  $('editable').hidden = !editable;
  document.querySelectorAll('.node').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.name === name)));
  const active = file.get('tick').calls_fns.indexOf(name);
  document.querySelectorAll('[data-link]').forEach((link,i) => link.classList.toggle('active', active < 0 || i===active));
  if (editable) {
    showSignature(src);
    applied = bodyOf(src).replace(/\n    /g,'\n');
    if (name === 'gravity') samples.gravity[1] ??= '-' + applied;
    expr.value = drafts.get(name) ?? applied;
    expr.setAttribute('aria-label', 'Edit ' + name + ' in Blood');
    expr.title = help[name];
    $('sample').textContent = applied === samples[name][1] ? 'Restore ' + name : samples[name][0];
    $('undo').hidden = history.length===0;
    changes();
  } else {
    $('source').textContent = src.trimEnd();
  }
  visualize(file,fn,drafts.has(name),append?'in':'out');
}

let busy = false;
async function edit(build, mode='edit') {
  if (busy) return;
  busy = true;
  const what = selected;
  $('workbench').inert = true;
  try {
    beginTrace();
    status();
    const next = await build();
    if (mode !== 'edit') record(mode, 'Restore module ' + next.index.merkle_root.slice(0,12));
    const engine = await instantiate(next);
    // Keep a broken expression from replacing the running simulation.
    for (const name of next.get('tick').calls_fns) {
      const inputs = [0.01,0.5,1,1.5,2,3,4,8];
      if (name === 'drag') inputs.push(0,...inputs.map(v=>-v));
      for (const x of inputs) {
        if (!Number.isFinite(engine.api[name](x))) throw Error(name + ' is undefined at ' + x + '. Try a nonzero denominator.');
      }
    }
    if (mode === 'undo') history.pop();
    else if (mode === 'reset') history.length=0;
    else {
      history.push(current);
      if (history.length > 12) history.shift();
    }
    if (mode === 'edit') drafts.delete(what);
    else drafts.clear();
    current = next;
    orbit.swap(engine);
    if (mode==='reset') orbit.reset();
    record('run', mode==='reset' ? 'Restart original orbit' : 'Swap Wasm instance · keep positions and velocities of ' + count.toLocaleString('en-US') + ' particles');
    await select(what, mode!=='reset');
    sky.draw();

  } catch (error) {
    record('stop','Keep the running module unchanged');
    status(error.message, true);
  } finally {
    busy=false;
    $('workbench').inert = false;
  }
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
  const bundled = JSON.parse($('bundled')?.textContent ?? '{}');
  const [response] = await Promise.all([fetch(bundled.moon ?? './blood-moon.wasm'), init(bundled.codec ?? './zstd.wasm')]);
  if (!response.ok) throw Error('Could not load blood-moon.wasm');
  current=original=await read(new Uint8Array(await response.arrayBuffer()));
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
  expr.oninput=()=>{
    changes();
    status();
    visualize(current,current.get(selected),drafts.has(selected),'typing');
  };
  expr.onkeydown=e=>{
    if ((e.ctrlKey || e.metaKey) && e.key==='Enter') { e.preventDefault(); $('apply').click(); }
  };
  $('apply').onclick=()=>edit(()=>patch(current,selected,expr.value,record));
  $('sample').onclick=async()=>{
    const name = selected;
    const sample = samples[name][1];
    const code = applied === sample ? bodyOf(await original.unfold(name)) : sample;
    if (selected === name) await edit(()=>patch(current,name,code,record));
  };
  $('undo').onclick=()=>edit(()=>history.at(-1),'undo');
  $('reset').onclick=()=>edit(()=>original,'reset');
}

boot().catch(error=>{ $('loading').textContent=error.message; });
