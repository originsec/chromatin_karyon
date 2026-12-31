// Derive the complete offline demo from the single trusted release module.
import { readFile, writeFile } from 'node:fs/promises';

const bytes = await readFile('dist/blood-moon.wasm');
const module = await WebAssembly.compile(bytes);
const [viewer] = WebAssembly.Module.customSections(module,'viewer');
if (!viewer) throw Error('Missing embedded viewer');
const html = new TextDecoder().decode(viewer).replace('__BLOOD_MOON_WASM__', bytes.toString('base64'));
await writeFile(process.argv[2] || 'dist/blood-moon.html', html);
