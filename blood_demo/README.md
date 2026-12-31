# Blood Moon

[Watch the 44-second film](https://raw.githubusercontent.com/originsec/chromatin_karyon/main/video/blood_moon.mp4) · [1080p master](https://raw.githubusercontent.com/originsec/chromatin_karyon/main/video/blood_moon_1080p.mp4) · [English captions](../video/blood_moon.srt)

A small orbital simulation written in [Blood](https://blood-lang.org/). The page loads exactly one asset for the demo, `blood-moon.wasm`. The same file carries the executable physics, the source of every function, a call graph, the editor, renderer and compression codec.

Try putting a minus sign before `12.0` in `gravity`. After a 200 ms pause in typing, the browser compiles the new expression. The particles keep their positions and velocities, but the moon now pushes them away. Select `spin` or `drag` to change a different force. Drag the moon, click to scatter dust, or use the arrow keys and space with the canvas focused.

The dotted strips under the editor show the actual compressed frames in the module. One column encodes one byte. When you unfold a function, an animated pulse follows the highlighted frame into the syntax tree. The tree comes from the same parser that compiles your expression. Select an operator in the tree to highlight the corresponding part of the code. The tree updates as you type and the pulse runs back to the frame when the new code takes effect. Select `tick` for the call graph of the read-only loop.

An unfinished expression or a failed numerical check leaves the last working version running. The editor keeps drafts for each function. Undo discards an unfinished draft or restores your previous version, grouping nearby keystrokes. The shortcuts wrap your current expression in parentheses before negating or scaling it, so they preserve any prefix or grouping you typed. Select the same shortcut again to restore your expression.

## Run locally

Install [Blood](https://blood-lang.org/) and Node.js with npm. This example was tested with Blood 0.0.28, LLVM's `wasm-ld` 22 and Node.js 26. If the linker is outside your PATH, set `BLOOD_WASM_LD` to its absolute path.

From `blood_demo/`, run

```sh
npm ci
blood check
blood test
npm run build
npm test
python3 -m http.server 8080 --bind 127.0.0.1 --directory dist
```

Visit [localhost:8080](http://localhost:8080). For one offline HTML file, run `npm run portable` after the build and open `dist/blood-moon.html`. Both versions keep edits in the browser. Reset restores the original simulation.

## How one file loads

The [loader](web/loader.html) fetches `blood-moon.wasm` once. It reads the `viewer` custom section as UTF-8 HTML, substitutes the module bytes as base64 at `__BLOOD_MOON_WASM__` and assigns that document to an iframe. The embedded viewer initializes the Zstandard codec directly from the `zstd` section. The `notice` section carries the license text. Like any page script, the viewer must come from a trusted deployment. The loader accepts no user-supplied file or URL.

For a clean deployment, serve only `dist/index.html` and `dist/blood-moon.wasm`. The optional `dist/physics.wasm` output has the same physics, source, index and build metadata without the viewer or codec. It is for non-browser hosts. The web demo never requests it.

## What runs where

* [main.blood](main.blood) contains the integrator and three forces. The release compiler builds it for `wasm32-unknown-unknown` as an import-free library. The host passes a mutable slice of particle positions and velocities to `tick`. JavaScript handles the canvas, input, initial conditions, particle recycling, and fixed timestep.
* [build.mjs](build.mjs) packages the module using the [WebAssembly binding](../CONTAINER_SPEC.md). The `idx` custom section names each function, its callers and callees, byte range, hashes and editable Wasm body index. The `ast` section holds a preamble and one independent Zstandard frame per function, including attributes and whitespace. The `prov` section carries the package manifest, compiler, flags, module root, and SHA-256 digests. The browser reads the selected frame, checks it and displays the source. The module does not map these custom sections into guest linear memory.
* [expression.mjs](src/expression.mjs) implements the browser compiler for a small subset of Blood. Each editable function takes and returns one `f64`. You can use decimal literals, the parameter, parentheses, unary minus, arithmetic, `if` with comparisons, and `std.f64.abs`, `std.f64.ceil`, `std.f64.floor`, and `std.f64.sqrt`. For instance, try `if r < 2.0 { -1.0 } else { 3.0 }`. The loop, types and exports stay fixed.
* [wasm.mjs](src/wasm.mjs) finds each implementation behind its Blood export shim. The build uses `@inline(never)` so the native loop still calls those bodies. A change to the compiler ABI can require updating this adapter. [container.mjs](src/container.mjs) replaces the selected body, compresses its source, and updates the offsets, hashes, and provenance. The browser instantiates the rebuilt module, checks sample inputs and copies the live particle state. Unrelated frames stay byte-identical. The container is unsigned. The integrity checks detect corruption and do not establish who produced it.
* [tests](tests/moon.test.mjs) compare edited functions and complete particle buffers against freshly compiled Blood programs. They also cover source recovery, corruption, revision replay and live swaps.

## Inspect the binary

After `npm run build`, inspect the index, unfold just one function, or reconstruct both input files in a new directory.

```sh
node unfold.mjs dist/blood-moon.wasm
node unfold.mjs dist/blood-moon.wasm gravity
node unfold.mjs dist/blood-moon.wasm --extract recovered
cd recovered
blood build --target wasm32-unknown-unknown --release --emit cdylib -o rebuilt.wasm
```

The recovered files describe the physics module. The canvas and browser editor run as host code inside the embedded viewer. See [NOTICE.txt](NOTICE.txt) for third-party licenses.
