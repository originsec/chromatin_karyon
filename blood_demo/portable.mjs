// Turn the static site into a single offline HTML file, including the runtime,
// codec and their licenses. The only copy of the program source is in Wasm.
import { readFile, writeFile } from 'node:fs/promises';

const embed = async name => 'data:application/wasm;base64,' + (await readFile('dist/'+name)).toString('base64');
const bundled = {moon:await embed('blood-moon.wasm'), codec:await embed('zstd.wasm')};
const script = await readFile('dist/app.mjs','utf8');
const notice = await readFile('NOTICE.txt','utf8');
const html = await readFile('dist/index.html','utf8');
const standalone = html.replace('<script type="module" src="./app.mjs"></script>', () =>
  '<!--\n'+notice+'\n-->\n<script type="application/json" id="bundled">'+JSON.stringify(bundled)+'</script>\n' +
  '<script type="module">\n'+script.replace(/<\/script/gi,'<\\/script')+'\n</script>');
await writeFile(process.argv[2] || 'dist/blood-moon.html',standalone);
