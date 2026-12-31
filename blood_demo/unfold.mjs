// Read only data. This tool never instantiates a module supplied on the CLI.
import { readFile, stat, mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { init } from '@bokuweb/zstd-wasm';
import { maxFileSize, read } from './src/container.mjs';

const [, , path, command, dir] = process.argv;
if (!path || (command === '--extract' && !dir)) {
  console.error('Usage: node unfold.mjs path.wasm [name | --extract new-directory]');
  process.exit(2);
}
await init();
if ((await stat(path)).size > maxFileSize) throw Error('File too large for this demo');
const file = await read(new Uint8Array(await readFile(path)));
if (command === '--extract') {
  const text = (await Promise.all([null,...file.index.order].map(name=>file.unfold(name)))).join('');
  await mkdir(dir);
  await writeFile(join(dir,'main.blood'),text,{flag:'wx'});
  await writeFile(join(dir,'package.blood'),file.info.manifest,{flag:'wx'});
} else if (command) process.stdout.write(await file.unfold(command));
else console.log(JSON.stringify({index:file.index,provenance:file.info},null,2));
