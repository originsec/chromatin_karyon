---
title: "Beyond Human Ergonomics: Programming Languages in the Era of AI"
subtitle: "What biology, chemistry, coding theory, and a working LLVM prototype taught me about self-carrying native executables for AI agents."
author: "David Kaplan"
date: "2026-12-27"
---

I've been wondering a lot lately about programming languages in the era of AI.

Most of the popular programming languages we use today share an underlying constraint: they were designed with our feeble human minds in mind. We use indentation and formatting rules so human eyes can trace scope. We reach for dynamic typing because it makes it easy for our feeble minds to sketch programs quickly. We write verbose keywords so that, six months from now, a human reading the file can still remember what it does. And at the other end of the pipeline, standard ahead-of-time (AOT) compilation drops us off a one-way cliff: once you compile your code into a stripped release binary, high-level types, side-effect boundaries, and contracts are normally gone.

When autonomous AI agents start doing most of the reading, writing, and maintenance of software, almost all of those ergonomic compromises flip upside down.

My very first thought when I started wondering about this was simple: if humans aren't reading the code, why not skip high-level languages altogether and just have AI models read and write machine code directly? The real numbers shoot that idea down immediately. Take a `240x240` dense matrix multiply compiled to native `x86_64` machine code and disassemble just the user functions: under a real 128K-vocabulary BPE tokenizer, that disassembly takes **14,306 BPE tokens**. The same program in canonical Karyon source takes **499 BPE tokens**, and its folded agent interface view takes just **202 BPE tokens**—roughly **71× smaller** than the assembly. Machine code doesn't just blow up context windows; it strips away types, side-effect boundaries, and contracts. Trying to maintain a compiled binary by reading raw assembly is a terrible way to spend an agent's context budget.

So we still want a concise, high-level representation. At the same time, if we don't have to optimize for human dynamic ergonomics, we don't need to pay the execution-speed penalty of an interpreted language like scalar Python—and we don't necessarily need the runtime startup and profiling machinery of a speculative JIT compiler either (even though warmed JIT loops can get close to native speed). Straight ahead-of-time compilation to native machine code is right there on the table.

Wait: if AOT compilation to native code is on the table, why aren't C and Rust already the end of the story? They're genuinely great—especially Rust, which gives you memory safety that my prototype doesn't have yet. The catch is that standard AOT binaries are still detached from their source. Hand an autonomous agent a deployed executable on a server, and it has to hunt down the matching Git repository, check out the exact commit, reconstruct the compiler flags, and hope nothing drifted between source and binary.

That led me to a much more specific question: **what if every compiled native binary carried (or cryptographically pointed to) a compact, canonical, lazily readable representation of its own source right inside the executable?** Has anyone already built something like this? And—a slightly wild question I couldn't stop thinking about—is there anything in biology, chemistry, or information theory that already solved a version of this problem?

What I'd like to describe here are what I've dubbed **self-carrying chromatin containers**: a format- and language-agnostic way of embedding source slices (that can be lazily unfolded), semantic interface indexes, integrity digests, and even formal proof modules directly inside compiled executables with zero runtime memory overhead. Our native reference implementation targets Linux ELF64, and our live browser debugger below targets WebAssembly, while the exact same four-section design binds cleanly to Windows PE/COFF and macOS Mach-O as well. I'll show what these containers look like on disk, where the idea came from in molecular biology, what problems they solve for AI coding agents, and how they work across a minimal experimental language (**Karyon**) as well as real-world **Rust** and **Anthropic's Rattle**, so read on.

Before we dive in, a quick heads-up: this post wanders through a lot of terms from compiler theory, Linux binary formats, molecular biology, computational chemistry, and coding theory. If a lot of these concepts are unfamiliar, you're in good company—I wasn't familiar with most of this stuff either before digging into it. I'll try to explain each idea briefly with concrete examples as we go, and I've tucked deeper primers into expandable boxes so you can open them when you're curious and skip right past them when you aren't.

<details>
<summary>Primer: AOT Compilation vs. Interpreters vs. JITs (and why it matters here)</summary>

An **interpreter** (for example, CPython running scalar Python loops) executes bytecode step by step at runtime, trading raw execution speed for flexibility. A **Just-In-Time (JIT) compiler** (such as V8 in Node.js or HotSpot on the JVM) compiles hot code paths to machine code while the program runs; warmed JIT loops can approach native speed, while paying runtime startup and profiling overhead. An **Ahead-of-Time (AOT) compiler** (like `clang` for C or `rustc` for Rust) compiles everything ahead of time to native CPU instructions for fast startup and peak throughput, typically leaving behind an executable that can't be reversed back to clean source unless extra metadata is embedded.

</details>

## Checking Prior Art First: What Already Exists (and What Doesn't)

Whenever you get excited about an idea like this, the first thing you should do is check who already beat you to it. Digging through the literature, it turns out that none of the individual building blocks here were invented out of thin air—a bunch of brilliant systems already solved pieces of this in separate silos:

- **Mobile Code and Embedded Representations:** Back in 1997, Michael Franz and Thomas Kistler introduced [Slim Binaries](https://dl.acm.org/doi/10.1145/265563.265576), shipping compressed portable ASTs compiled at load time, later refined into typed SSA form in [SafeTSA](https://dl.acm.org/doi/10.1145/378795.378825) (Amme et al., 2001). [WebAssembly](https://dl.acm.org/doi/10.1145/3062341.3062363) (Community Group formed in 2015; foundational PLDI 2017 paper; W3C Recommendation 2019) standardized portable binaries with linear-memory boundary sandboxing and arbitrary custom sections (leaving intra-memory guest buffer bounds and lifetimes to the source language). On native binaries, LLVM's `-gembed-source` vendor extension to [DWARF 5](https://dwarfstd.org/dwarf5std.html) embeds raw source text inside `.debug_line_str`, while Apple bitcode and CUDA fatbins carry lower-level IR/PTX alongside native machine code. [SLSA](https://slsa.dev/) standardizes build provenance metadata.
- **Content-Addressed Code and Projectional Views:** [Unison](https://www.unison-lang.org/) (a garbage-collected language with an experimental native backend) identifies immutable definitions by semantic content hash in an external database so renaming never breaks dependencies, and Maziarz et al. formalized [Hashing Modulo Alpha-Equivalence](https://dl.acm.org/doi/10.1145/3453483.3454088) (PLDI 2021). Treating human syntax as a deterministic view projected over canonical structure goes back to structure editors like [Hazel](https://dl.acm.org/doi/10.1145/3290327).
- **Verified Code and Effect Systems:** [Proof-Carrying Code](https://dl.acm.org/doi/10.1145/263699.263712) (Necula & Lee, 1996; Necula, 1997) attaches explicit machine-checkable proof objects to native code (enforcing whichever safety policy the proof checker specifies), whereas [Typed Assembly Language](https://dl.acm.org/doi/10.1145/268946.268954) (Morrisett et al., 1998) encodes type and memory safety directly in a typed assembly type system—both delivering load-time guarantees far stronger than my current prototype. Static effect annotations trace back to [Lucassen & Gifford](https://dl.acm.org/doi/10.1145/73560.73564) (POPL 1988), whereas full algebraic effects with resumable handlers appear in languages like [Koka](https://dl.acm.org/doi/10.1145/3009837.3009872) (Leijen, 2017).
- **AI-Oriented Languages and Constrained Generation:** [MoonBit](https://dl.acm.org/doi/10.1145/3643795.3648376) (Fei et al., LLM4Code 2024) focuses on fast incremental builds and `.mbti` interface files for agents; [Mog](https://moglang.org/) targets compact capability-sandboxed agent plugins; Anthropic's [Rattle](https://github.com/anthropics/rattle) (released December 17, 2026 as an unmaintained Apache-2.0 research preview) pairs a Rust-inspired, dependently typed language (`requires`/`ensures` contracts) with the `AnTT` cubical proof assistant down to a formal `x86-64` Linux machine model so builds fail without machine-checked proofs; [TypeFly / MiniSpec](https://arxiv.org/abs/2312.14950) trims token latency for robotic planning; [Compiler.next](https://arxiv.org/abs/2510.24799) explores search-based compilation of foundation-model pipelines; [AI Coders Are Among Us](https://dl.acm.org/doi/10.1145/3650212.3680347) (Sun et al., ISSTA 2024) studies token-efficient grammars; and [Type-Constrained Code Generation](https://dl.acm.org/doi/10.1145/3729274) (Mündler et al., PLDI 2025) enforces well-typedness within a grammar-guided LLM decoding framework.

The narrow gap to explore was combining **seekable per-function lazily compressed source slices**, **content-addressed hashing**, **static effect annotations and contracts**, and **runtime-plane section-digest verification**, all inside a format-agnostic non-loadable binary container designed for source-less agent inspection and rebuilds. I prototyped this natively on Linux ELF64 and it's live in the browser on WebAssembly.

## What Biology, Chemistry, and Coding Theory Taught Me

One of the coolest parts of working through this was stepping outside computer science and asking whether other disciplines had already wrestled with the exact same trade-offs. Three fields handed me analogies that directly shaped the design—they're engineering intuition rather than formal proofs, and keeping the science accurate matters.

### Molecular Biology: Co-Packaging and Chromatin Folding

In 1970, Francis Crick articulated the [Central Dogma of Molecular Biology](https://www.nature.com/articles/227561a0): sequence information transfers from nucleic acid (DNA/RNA) to protein, and does not transfer backward from protein sequence to nucleic acid. Folded enzymes run biochemistry at blistering speed, just like native machine code runs at full silicon speed—and in neither world do you reverse-engineer the folded machine to edit its blueprint.

Independently of the Central Dogma, eukaryotic cells evolved a storage architecture that blew my mind once I saw the parallel. Cells co-package DNA in the nucleus and transcribe blueprints out to cytoplasmic ribosomes to synthesize proteins. A human haploid genome contains roughly 3 billion base pairs (about 6 billion in a diploid somatic cell). Scanning all of that linearly every time a cell needs one enzyme would be wildly impractical. Instead, eukaryotic cells wind DNA tightly into **chromatin**, keeping most regions selectively inaccessible in any given cell type while exposing compact regulatory regions (promoters and enhancers) that open specific genes on demand.

![In eukaryotic cells, chromatin packages up most of the genome inside the nucleus and opens one gene at a time for the ribosome to build a folded protein.](images/01-chromatin-folding.png)

<details>
<summary>Primer: How Chromatin Folding Maps Directly to Karyon's ELF Sections</summary>

In Karyon, the `.karyon.ast` ELF section plays the role of packed DNA: each function's canonical source is independently compressed into its own `zstd` slice and stored folded on disk. The `.karyon.idx` ELF section acts as the exposed regulatory chromatin index: it contains only function names, parameter/return types, effect sets, contracts, 256-bit hashes, and exact `(ast_offset, ast_zstd_len)` byte pointers. When an agent runs `karyon inspect --agent`, the CLI reads `.karyon.idx` and `.karyon.prov` directly via unbuffered `os.pread` without reading `.text` or decompressing any function body. Only when the agent runs `karyon unfold <bin> <hash>` does Karyon issue an unbuffered `os.pread` at `sh_offset + ast_offset` and single-frame decompress that single function's slice—just as Claude decompressed 74 of 321 compressed bytes in `metrics_bin` below.

</details>

### Computational Chemistry: InChI and SELFIES

Chemists ran into the AI-representation problem years before coding agents went mainstream, and two chemical formats taught me opposite lessons:

- **[InChI (IUPAC International Chemical Identifier)](https://jcheminf.biomedcentral.com/articles/10.1186/s13321-015-0068-4):** Because the same molecule can be drawn or serialized in dozens of ways, InChI canonicalizes molecular connectivity into a deterministic layered identifier, whose fixed-length 27-character `InChIKey` is derived from two truncated SHA-256 hash blocks (65 and 37 bits) plus version/protonation flags. That directly inspired Karyon's alpha-normalized content hashing.
- **[SELFIES](https://iopscience.iop.org/article/10.1088/2632-2153/aba947):** Early generative chemistry models trained on compact `SMILES` strings often emitted broken syntax or impossible valences. SELFIES solved this with a state-machine encoding guaranteeing syntactic and valence-constrained molecular *graph* validity (though not chemical stability or synthesizability), at a character-length verbosity trade-off. The lesson for me was not to build an over-constrained 100%-valid string encoding, but to pair a small, unambiguous S-expression grammar with a fast deterministic static checker emitting structured JSON diagnostics.

<details>
<summary>Primer: Alpha-Normalized Content Hashing and Tarjan SCCs</summary>

If you rename every local variable in a function from `p` to `prime_candidate` and reformat all whitespace, the function computes the exact same thing. Karyon normalizes each function using a lexical scope stack (covering parameters, `let`, `mut`, `for`, `do`, `if` branches, and `while` bodies) that maps local bindings to deterministic positional slots (`$0`, `$1`, ...), replaces non-recursive callees with their full 256-bit SHA-256 hashes, and detects mutually recursive cycles via Tarjan's strongly connected components algorithm (excluding loop binders from call edges and breaking symmetric ties by codepoint name order) before hashing the cycle and each member to 256-bit SHA-256. Reformatting or renaming locals leaves the hash identical; changing logic—or changing a callee—ripples upward automatically.

</details>

### Coding Theory: Why Stochastic Models Need Structured Redundancy

When I first started thinking about an AI-native language, my instinct was to make it as hyper-terse as possible to cram more code into a context window. Coding theory talked me straight out of that.

Large language models are "noisy" (this is what we mean by stochastic): they probabilistically sample tokens rather than copying bits deterministically. In coding theory, stripping redundancy packs valid codewords closer together. When a language has minimum code distance 1, *some* pairs of distinct valid programs differ by a single symbol—meaning an accidental single-token slip can silently compile as a different valid program instead of raising an error. (To be exact: even Karyon still has global minimum edit distance 1, since changing literal `2` to `3` is valid, and formal error-detection bounds guarantee catching $d-1$ errors for distance $d$.)

Static typing, explicit numeric conversions, immutable variable bindings, and declared side-effect sets add a modest token and authoring cost, but they act as **error-detecting** checks (not error-correcting; the compiler deterministically flags structural mistakes and the agent uses the structured JSON diagnostic to repair them).

![Canonical graph hashing collapses renamed variants into one shared hash, while static checks carve rejection space around valid programs to catch stochastic slips.](images/02-chemistry-and-code-distance.png)

<details>
<summary>Primer: Code Distance vs. Shannon's Noisy-Channel Theorem</summary>

Shannon's 1948 noisy-channel coding theorem establishes theoretical limits on reliable communication rates over a noisy channel. Static checking in a programming language works on a simpler coding-theory intuition: **code distance**. By adding structural constraints (types, immutability, effect annotations), we carve invalid rejection space *between* valid programs so many accidental single-token edits fall into the rejected gap and get caught before execution.

</details>

## Building Karyon: A Working Prototype

Rather than just writing a thought piece, I wanted to see what happens when you actually build this thing end to end. So I built **Karyon** (Greek: *nucleus*)—a roughly 2,150-line Python compiler, static checker, alpha-normalized content-hasher, LLVM IR backend, and self-carrying Linux ELF64 container toolchain. Everything (code, benchmarks, tests, agent transcripts, and the arXiv-format LaTeX preprint) is MIT-licensed open source at [github.com/originsec/karyon](https://github.com/originsec/karyon).

### The Language (1,018 Real BPE Tokens in `SPEC.md`)

Karyon uses an unambiguous prefix S-expression grammar whose complete prompt-ready specification (`SPEC.md`, reproduced in full at the bottom of this post) takes **1,018 real BPE tokens** (`3,083` characters):

- **Strict static types:** Value types are `i64`, `f64`, `u8`, `bool`, `buf_u8`, and `buf_f64` (`void` is return-only). Local `let` (immutable) and `mut` (mutable) bindings infer their types, numeric casts (`i2f`, `f2i`, `i2u8`, `u82i`) are always explicit, float literals must be finite, and buffers are not comparable.
- **Static effect annotations (not full algebraic effects):** Each function declares an effect subset from `{alloc, write, io}`. Heap allocation and `free` require `alloc`; buffer writes (`put`) require `write`; printing requires `io`. Calling `g` from `f` requires `effects(g) ⊆ effects(f)`. Because `put` requires `write`, an empty effect set `()` genuinely rules out allocation, I/O, and buffer writes transitively (while still permitting local `mut` state and reads from caller-supplied buffers).
- **Pure `pre`/`post` contracts:** Contracts must typecheck as `bool` under `()`, and postconditions evaluate against the function's original entry parameter bindings plus `res` (for buffers, preserving the pointer binding rather than snapshotting buffer contents). In **Tier 0 (`fast`)**, contracts compile to runtime traps emitting JSON diagnostics and exit code `101`. In **Tier 1 (`release`)**, contracts are cleanly elided—I deliberately avoid lowering unverified preconditions to `@llvm.assume`, because an incorrect LLM-written precondition would become LLVM undefined behavior.

Here is the [Sieve of Eratosthenes](https://en.wikipedia.org/wiki/Sieve_of_Eratosthenes) written in Karyon:

```karyon
(mod sieve
  (fn mark_composites ((flags buf_u8) (n i64)) void (write)
    (pre (> n 1))
    (mut p 2)
    (while (<= (* p p) n)
      (if (== (get flags p) (i2u8 0))
        (for (m (* p p) (+ n 1) p)
          (put flags m (i2u8 1))))
      (set p (+ p 1))))

  (fn count_primes ((n i64)) i64 (alloc write)
    (pre (> n 1))
    (post (>= res 0))
    (let flags (new_u8 (+ n 1)))
    (mark_composites flags n)
    (mut cnt 0)
    (for (i 2 (+ n 1))
      (if (== (get flags i) (i2u8 0))
        (set cnt (+ cnt 1))))
    (free flags)
    cnt)

  (fn main () i64 (alloc io write)
    (print_i64 (count_primes 5000000))
    0))
```

You can't miss each function's side-effect boundary: `mark_composites` writes to its caller's buffer (`(write)`), `count_primes` allocates and frees scratch memory (`(alloc write)`), and `main` prints the result (`(alloc io write)`). If an agent accidentally drops a `print_i64` call inside an effect-free `()` function like Mandelbrot's `in_set`, the compiler rejects it statically with structured JSON:

```json
{"ok": false, "errors": [{
  "code": "E_EFFECT", "fn": "in_set",
  "node": "(print_i64 k)", "expected": "io", "actual": "[]",
  "message": "Operation requires effect 'io' not declared in function signature"
}]}
```

### Human Readability as a View (Not the Storage Format)

Karyon stores canonical S-expressions inside the binary, not human-formatted code. If you do want a familiar indented view, `karyon.py view sieve_bin --fn count_primes` projects the embedded AST into clean pseudocode directly from the compiled executable:

```pseudocode
fn count_primes(n: i64) -> i64  // #64625ead2e4c [alloc+write]
  requires (n > 1)
  ensures  (res >= 0)
{
  let flags = new_u8((n + 1))
  mark_composites(flags, n)
  let mut cnt = 0
  for i in 2..(n + 1) {
    if (flags[i] == i2u8(0)) {
      cnt = (cnt + 1)
    }
  }
  free(flags)
  cnt
}
```

My honest expectation going forward is that we won't have manual human auditors reading source files by hand for much longer, and if a human audit is ever needed, we'll likely use LLMs to translate and explain the system's view for us anyway. Still, because it's useful to have a deterministic escape hatch that doesn't depend on a model to inspect what's inside a binary, Karyon includes this zero-LLM projector out of the box.

### How Self-Carrying Chromatin Containers Work on Disk (Format-Agnostic Model + ELF64 Reference)

The notion of a self-carrying chromatin container has nothing to do with Linux or ELF. Any executable format that allows you to include named, non-loadable (non-mapped) byte ranges will do, since the OS or VM loader simply ignores those bytes when starting up the process while external tools seek directly to them on disk. We separate four logical sections (`karyon.idx`, `karyon.ast`, optional `karyon.proof`, and `karyon.prov`) from the runtime execution plane, and every major executable format already has a clean place to put them with zero runtime RAM overhead:

| Format | Platform | Non-Loadable Mechanism | Loader Behavior | Status |
|---|---|---|---|---|
| **ELF64** | Linux, BSD, Android | Custom sections with `SHF_ALLOC = 0` (`sh_addr = 0`) | Ignored (outside `PT_LOAD`) | Native reference impl. |
| **PE/COFF** | Windows x64/ARM64 | Non-mapped `IMAGE_DIRECTORY_ENTRY_DEBUG` (`AddressOfRawData = 0`) or structured trailing overlay | Never mapped into `SizeOfImage` | Architectural binding |
| **Mach-O** | macOS, iOS | `LC_NOTE` load commands (`data_owner[16]`, `offset`, `size`) | Never mapped by `dyld`; covered by `codesign` | Architectural binding |
| **WebAssembly** | Browser, WASI, edge | Custom Sections (`section id = 0`) | Ignored at instantiation per spec | Live web impl. (below) |

In the case of our native Linux ELF64 reference implementation, after Karyon IR (or Rust or Rattle) is compiled down to native `x86_64`, the toolchain uses `objcopy` to add `.karyon.*` sections with `contents,readonly` (explicitly omitting `SHF_ALLOC` / `A`). The interactive browser debugger below, on the other hand, implements the WebAssembly Custom Section binding (`section id = 0`) live in JavaScript. For Windows PE/COFF, even sections marked `IMAGE_SCN_MEM_DISCARDABLE` still take up virtual address space in `SizeOfImage`, so true zero-RAM storage uses non-mapped debug-directory entries (`AddressOfRawData = 0`, non-zero `PointerToRawData`) or a structured trailing overlay. On macOS/iOS Mach-O, all four logical names fit directly inside `LC_NOTE` load commands (`data_owner[16]`), which `dyld` never maps and Apple `codesign` covers automatically. You can look at our Linux ELF64 layout directly with `readelf -SW` on the compiled `sieve` binary:

```text
  [Nr] Name              Type            Address          Off    Size   ES Flg Lk Inf Al
  [12] .text             PROGBITS        0000000000001060 001060 0005f7 00  AX  0   0 16
  [14] .rodata           PROGBITS        0000000000002000 002000 00000a 00   A  0   0  4
  [25] .data             PROGBITS        0000000000004018 003018 000010 00  WA  0   0  8
  [28] .karyon.ast       PROGBITS        0000000000000000 003043 000180 00      0   0  1
  [29] .karyon.idx       PROGBITS        0000000000000000 0031c3 000356 00      0   0  1
  [30] .karyon.prov      PROGBITS        0000000000000000 003519 00021d 00      0   0  1
```

Look at the `Flg` column: `.text`, `.rodata`, and `.data` carry `A` (`SHF_ALLOC`), so they live inside `PT_LOAD` segments mapped by the Linux kernel loader. The three `.karyon.*` sections have an empty `Flg` column and virtual address `0x0`, so the kernel ignores them at process launch (just like `.debug_*` or `.comment` sections).

![A format-agnostic self-carrying chromatin container (shown here with our Linux ELF64 reference binding) separates loadable machine code mapped by the OS or VM loader from non-loadable index, AST, proof, and provenance sections used only by agent tools.](images/03-elf64-chromatin-container.png)

<details>
<summary>Primer: What Integrity Verification Checks (and What It Doesn't)</summary>

The `karyon.py verify` command checks and exits with status `1` on any failure:

1. All `.karyon.*` sections are unique and have `SHF_ALLOC == 0`
2. `alloc_sections_sha256` matches a freshly computed SHA-256 over every `SHF_ALLOC` ELF section in table order (format `2.1`, with legacy format `2.0` verification retained for preserved historical artifacts; note this hashes `SHF_ALLOC` sections, not ELF/program headers or entry points)
3. Provenance metadata (`format`, `module`, `target_arch` matching ELF `e_machine`, `ast_embedded`, `ast_raw_bytes`, `ast_zstd_bytes`) satisfies strict schema invariants (rejecting boolean offsets or non-zero AST sizes on stripped binaries), and every per-function `zstd` slice in `.karyon.ast` forms an exact non-overlapping single-frame partition (zero trailing `unused_data`) whose parsed function name matches its index entry
4. Re-hashing `.karyon.ast` reproduces the 256-bit Merkle root, and every signature, effect set, and contract in `.karyon.idx` matches the AST

With `--no-embed`, both `.karyon.ast` and `.karyon.idx` are omitted and `verify` honestly reports `"skipped_stripped"`. Note that `--no-embed` does not strip native symbol tables or Tier-0 `.rodata` contract trap strings (full confidentiality requires Tier-1 builds plus symbol stripping). Also: without an external cryptographic signature or reproducible build, self-contained digests protect against accidental corruption and partial edits, *not* an adversary who replaces both `.text` and `.karyon.prov` together; and GNU `strip --strip-all` preserves `.karyon.*` sections, whereas `llvm-strip --strip-all` removes them.

</details>

### An Explicit Safety Caveat: Karyon Is Not Memory-Safe

Before seeing it in action or looking at numbers, I want to be completely transparent about a major limitation of this initial prototype: **Karyon is not memory-safe.** Buffer `get`/`put` operations perform no bounds checks, `free` does not prevent use-after-free or double-free, `calloc` null returns are unchecked, and signed integer division/remainder by zero, `INT64_MIN / -1`, `INT64_MIN % -1`, and out-of-range `f2i` inherit LLVM undefined behavior. Rust, one of our benchmark baselines, prevents that class of memory bugs via compile-time ownership checks combined with runtime bounds checks. Closing this gap in Karyon will require tracked buffer lengths and affine/linear ownership.

## The Empirical Numbers

All benchmarks below were run on an AMD Ryzen 9 7900X (`x86_64`, Linux 7.3.6) with `clang 23.1.5`, `rustc 1.97.1`, `Node.js v26.13.1`, and `Python 3.14.10`. All 11 targets per benchmark were verified to produce identical printed outputs (`sieve`: N = 5,000,000, output `348513`, 3 functions; `mandelbrot`: 800x800, output `108635`, 3 functions; `matmul`: 240x240 dense `f64`, output `3382138.612070`, 5 functions).

### 1. Runtime Speed, Ablations, and Compile Latency

To separate process startup from JIT speed, I measured Node.js V8 both as a cold subprocess (Node's empty startup alone takes a median `19.47 ms`) and warmed in-process. Table cells show median runtime (and IQR in parentheses) over N = 30 runs for Karyon Tier 1 packed/clean, N = 15 for other native and V8 targets, and N = 3 for Python; compile times are medians over N = 5 warm-cache builds. Bold marks the fastest median in each row.

| Benchmark | Py3 in-proc | V8 subproc | V8 in-proc | C `-O0` | C `-O3` | Rust `-O3` | Karyon T0 | Karyon T1 packed | Karyon T1 clean | T1 ext / no-FMA | T1 / C `-O3` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `sieve` run (ms) | 311.52 (4.06) | 35.41 (2.27) | 10.14 (0.32) | 23.83 (1.02) | **6.41** (0.41) | 8.30 (0.43) | 27.93 (1.33) | 6.68 (0.46) | 6.55 (0.51) | 6.51 / 6.62 | 1.04× |
| `mandelbrot` run (ms) | 1978.64 (46.71) | 69.14 (3.40) | 43.12 (0.50) | 123.55 (0.98) | 43.26 (0.34) | 44.66 (0.51) | 123.49 (0.64) | **39.94** (0.40) | 39.99 (0.62) | 40.32 / 44.53 | 0.92× |
| `matmul` run (ms) | 1488.78 (42.49) | 40.79 (3.98) | 11.71 (0.70) | 19.18 (4.04) | 1.84 (0.22) | 2.14 (0.20) | 20.92 (0.57) | 1.86 (0.12) | **1.82** (0.14) | 2.28 / 1.89 | 1.01× |
| `sieve` compile (ms) | — | — | — | **46.81** | 58.73 | 68.00 | 54.92 | 69.03 | — | — | — |
| `mandelbrot` compile (ms) | — | — | — | **45.48** | 51.83 | 61.32 | 55.78 | 63.70 | — | — | — |
| `matmul` compile (ms) | — | — | — | **46.44** | 66.60 | 82.32 | 55.12 | 78.99 | — | — | — |

Four honest takeaways from this table:

1. **C-parity native speed plus two controlled ablations.** Karyon and C both compile through `clang 23.1.5 -O3 -march=native`, landing at `0.92×–1.04×` of C. Two controlled ablations explain the details: toggling `internal` linkage off on `matmul` slows Karyon from `1.86 ms` (`1.01×` C) to `2.28 ms` (`1.24×` C), directly confirming linkage as the reason an earlier external-linkage build lagged; and disabling FMA contraction (`--no-fma`) slows `mandelbrot` from `39.94 ms` (`0.92×` C) to `44.53 ms` (`1.03×` C), showing that the `0.92×` win depends on FMA contraction.
2. **Packed-vs.-clean runtime differences fall within run-to-run IQR.** Over 30 fixed-order runs each, packed Karyon binaries differed in median runtime from stripped clean builds by `+0.131 ms` (`sieve`), `-0.051 ms` (`mandelbrot`), and `+0.040 ms` (`matmul`)—all falling within the measured run-to-run IQRs (`0.12–0.62 ms`).
3. **Karyon does *not* compile faster than `clang`.** The Python frontend checks, hashes, round-trip verifies, and emits IR in `0.76–1.42 ms` in-process, but shelling out to `clang` and `objcopy` makes Tier-1 builds `10–12 ms` slower than `clang -O3` (`63.7–79.0 ms` vs. `51.8–66.6 ms`) and Tier-0 (`54.9–55.8 ms`) slower than `clang -O0` (`45.5–46.8 ms`).
4. **In-process seeking is sub-millisecond; fresh Python CLI startup is ~55 ms.** In-process unbuffered `os.pread` reads take `0.042–0.050 ms` for `inspect` and `0.045–0.052 ms` for `unfold`, while launching a fresh `python3 karyon.py inspect --agent` subprocess takes `54.2–56.0 ms` because of Python startup and module imports.

### 2. Real BPE Token Counts and Container Footprint

Rather than approximating tokens with a regex, I ran every benchmark file, `inspect --agent` output, and non-duplicated `x86_64` disassembly through `llama-tokenize` (`llama.cpp` b12632) using a real 128K-vocabulary BPE tokenizer (`humanizer-mini-14b-Q4_K_M.gguf`; note that this is a local open-weight BPE tokenizer, not Claude's proprietary tokenizer). Minified C preserves preprocessor directives and passes `clang -fsyntax-only`.

| Benchmark | `inspect --agent` | Karyon fmt (min) | C fmt (min) | Rust fmt (min) | JS fmt (min) | Py3 fmt | Karyon / C Disasm | `.text` B | `.ast` zstd | All 3 secs | Karyon Δ | C `.src.zst` Δ |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `sieve` | **117** | 254 (231) | 235 (218) | 185 (163) | **156** (142) | 158 | 5,567 / 5,004 | 1,527 | 384 B | 1,779 B | +2,000 B | +400 B |
| `mandelbrot` | **156** | 357 (329) | 322 (301) | 297 (272) | 255 (236) | **236** | 2,471 / 2,805 | 787 | 432 B | 1,871 B | +2,104 B | +464 B |
| `matmul` | **202** | 499 (456) | 514 (478) | 422 (389) | 387 (358) | **327** | 14,306 / 14,306 | 3,725 | 622 B | 2,489 B | +2,712 B | +536 B |

This surfaced an important negative result alongside the positive one: **formatted Karyon uses *more* real BPE tokens than Rust, JavaScript, and Python on all three benchmarks** (and slightly more than C on `sieve` and `mandelbrot`) on this 128K BPE tokenizer. Two likely factors contribute: prefix S-expressions and explicit casts split into extra subwords under this vocabulary, and our Karyon files also carry explicit effect sets and `pre`/`post` contracts absent from the C, Rust, JS, and Python baselines.

Meanwhile, `inspect --agent` takes only **117 to 202 BPE tokens**: that is **2.2×–2.5× smaller** than full Karyon source, and **15.8×–70.8× smaller** than non-duplicated Karyon `x86_64` disassembly (`2,471–14,306` tokens; C disassembly is `2,805–14,306`). On disk, the entire three-section container adds `+2,000` to `+2,712` bytes to an executable—`+1,600` to `+2,176` bytes more than our plain `.src.zst` baseline (a single `zstd -12` compressed copy of `main.c` attached as a custom ELF section; discussed further below).

### 3. Exhaustive 132-Mutant Fault-Injection Study

To test what Karyon's static checks do and don't catch, I exhaustively enumerated all **132 distinct single-site mutants** generated by our mutation operators across the three benchmarks (no sampling with replacement), including three realistic structural slip sub-classes (`set` → `let` shadowing, use-site variable swaps `zr` → `zi` and `cr` → `ci`, and effect widening), and executed all 44 semantic operator mutants under Tier 0 on reduced inputs (`sieve` N=1000, `mandelbrot` 60x60x50, `matmul` 16x16; `1.5 s` timeout). Note that classes 1–3 violate checker rules by construction, and some semantic mutants access out-of-bounds memory under Karyon's unchecked buffers.

| Fault Class | Distinct Mutants | Caught Statically (`0.237 ms` median) | Passed Static (Not Exec) | Tier-0 Contract Trap | Timeout / Crash | Silent Wrong / Same Out |
|---|---:|---:|---:|---:|---:|---:|
| Type & explicit cast faults (`1`↔`1.0`, dropped casts) | 52 | 52 (100%) | 0 | — | — | 0 |
| Immutability & undefined identifier faults | 12 | 12 (100%) | 0 | — | — | 0 |
| Effect under-declaration faults (all verified `E_EFFECT`) | 11 | 11 (100%) | 0 | — | — | 0 |
| Structural slips (`set`→`let` 0/6, var swap 0/5, effect widen 2/2) | 13 | 2 (15.4%) | 11 | — | — | — |
| Semantic operator faults (Tier-0 exec on reduced inputs) | 44 | 0 (0%) | 0 | 2 (4.5%) | 6 | 30 wrong, 6 same out |
| **Total** | **132** | **77 (58.3%)** | **11** | **2** | **6** | **36** |

This gives an honest boundary: static checking rejects 100% (75/75) of rule-violating type, immutability, undefined-name, and effect under-declaration faults, with an overall median static check time of `0.237 ms` across all 132 mutants (Rust similarly rejects type, mutability, and undefined-name faults statically while also preventing memory errors). Among realistic structural slips, both effect-widening mutants (2/2) were caught via caller effect checking, while `set`→`let` shadowing (0/6) and use-site variable swaps (0/5) passed silently. And lightweight numeric contracts like `(>= res 0)` trapped only 2 of 44 semantic operator bugs at runtime (with 6 crashing or timing out, 30 producing wrong outputs, and 6 matching the reduced-input output without proving equivalence). Static rules filter structural noise fast, while semantic assurance still requires property tests or formal proofs.

## Watching an AI Agent Patch a Binary With Zero Source Files

### 1. Zero Helper Scripts: Giving Claude Code Only `CONTAINER_SPEC.md`

Even better than including a `.py` helper CLI alongside a binary is that, since a chromatin container is an open wire format, an agent doesn't need any custom script at all—just the container specification. To test this directly, I placed **Claude Code** (`claude-opus-5-6`) in an otherwise empty directory (`/tmp/karyon_speconly_demo`) with just two files: a compiled, memory-safe Rust chromatin binary (`metrics_rs_bin`, which prints `110`) and `CONTAINER_SPEC.md` (7,435 bytes / 2,303 BPE tokens during the run; later refined with a two-line clarification Claude itself suggested to 7,691 bytes / 2,376 BPE tokens). No `.py` script, no `.rs` source file, no Git repo.

In **5 Bash commands with zero retries and zero errors** (`53.3 s` total wall time; see `agent_demo/spec_only_transcript.md` for the full trace), Claude read `CONTAINER_SPEC.md`, wrote its own compact 25-line unbuffered `os.pread` ELF64 reader (including a read-audit log showing it never touched `.text` or `.karyon.ast` during inspection), parsed `.karyon.prov` (`521 B`) and `.karyon.idx` (`1,222 B`), and lazily unfolded **only** `score_item`—reading just **51 of 327 compressed bytes (15.6%)** in a single `pread`. Then it edited `x * 2` to `x * x` in ordinary Rust, compiled with stock `rustc 1.97.1` using the `opt_flags` from `.karyon.prov`, recomputed `alloc_sections_sha256` and `merkle_root`, compressed each slice independently with `zstd -12`, attached all three non-`ALLOC` sections via `objcopy` into `metrics_rs_v2`, cleaned up its temporary scratch directory, and ran it (`110` → `385`):

```bash
$ ./metrics_rs_bin
110
$ ./metrics_rs_v2
385
$ python3 rust_demo/karyon_rs.py verify ./metrics_rs_v2
{
  "ok": true, "format": "2.1-rust", "non_alloc_flags_ok": true,
  "alloc_sections_digest_ok": true, "target_arch_ok": true,
  "slices_single_frame_ok": true, "ast_merkle_verified": true,
  "idx_matches_ast": true,
  "merkle_root": "d57004d851d7985dada96186ebaec3c881b7e12cd194f9e238d3f05788d5ea85"
}
```

For good measure, I ran our unmodified `rust_demo/karyon_rs.py verify` against the `metrics_rs_v2` binary that Claude had repacked purely from `CONTAINER_SPEC.md`. All six integrity checks passed on the first go-round (`"ok": true` across `non_alloc_flags_ok`, `alloc_sections_digest_ok`, `target_arch_ok`, `slices_single_frame_ok`, `ast_merkle_verified`, and `idx_matches_ast`). And Claude actually noticed something I hadn't spelled out in the spec: full digest verification has to read `.text` and all slices, so it needs to run as a separate pass from lazy `inspect`/`unfold`. I added that clarification straight back into `CONTAINER_SPEC.md`.

### 2. Testing the Karyon Toy Language: Zero-Source Patch + Fresh Synthesis

To test this minimal Karyon toy language (both zero-source binary patching and writing a brand-new program from `SPEC.md`), I ran a second isolated **Claude Code** (`claude-opus-5-6`) session in a directory containing only `metrics_bin`, `karyon.py`, and `SPEC.md` (no Git repo, no `.krn` source files).

I gave Claude two real tasks: first, inspect `metrics_bin` (which prints `110`), find the function that doubles each item, change it to square each item without unpacking unrelated functions beforehand, verify the rebuilt binary, and run it; second, write a brand-new Karyon program in the same session using `SPEC.md`.

First, Claude verified the binary's embedded digests (which checks the full embedded AST) and inspected its folded chromatin index:

```bash
$ ./metrics_bin
110
$ python3 ./karyon.py verify ./metrics_bin
{"ok": true, "non_alloc_flags_ok": true, "alloc_sections_digest_ok": true,
 "ast_merkle_verified": true, "idx_matches_ast": true,
 "merkle_root": "0b41f81ef621ae3bbe3489d968c3372cdc4a35282577b11b19492a3ee4895fb5"}
$ python3 ./karyon.py inspect --agent ./metrics_bin
(idx metrics #0b41f81ef621
  (sig clamp ((x i64) (lo i64) (hi i64)) i64 () (pre (<= lo hi)) #e08afccd)
  (sig score_item ((x i64)) i64 () (pre (>= x 0)) (post (>= res 0)) #360017ce)
  (sig sum_window ((n i64)) i64 () (pre (> n 0)) #3cff5901)
  (sig main () i64 (io) #32bfcf39))
```

Notice what `inspect --agent` printed: four compact lines describing each function's signature, effect set, contracts, and content hash. **`inspect` seeks straight to `.karyon.idx` and `.karyon.prov` and never decompresses any function bodies.**

Next, Claude lazily unfolded *only* `score_item` by hash prefix `360017ce`. `unfold` sought to `score_item`'s byte slice inside `.karyon.ast` and decompressed just **74 out of 321 compressed bytes**:

```bash
$ python3 ./karyon.py unfold ./metrics_bin 360017ce
{
  "name": "score_item",
  "hash": "360017cec7466774bb113943d059597b7628cbf74865efabc71de9893af4c77c",
  "zstd_bytes_read": 74,
  "total_ast_section_bytes": 321,
  "canonical_source": "(fn score_item ((x i64)) i64 () (pre (>= x 0)) (post (>= res 0)) (* x 2))"
}
```

Before patching, Claude never unfolded `clamp`, `sum_window`, or `main`. It created a one-line patch file `score_item.patch.krn` replacing `(* x 2)` with `(* x x)` and ran an offline binary-to-binary rebuild (and afterwards ran `view ./metrics_v2` to review all four projected functions):

```bash
$ python3 ./karyon.py patch ./metrics_bin 360017ce score_item.patch.krn -o ./metrics_v2
$ python3 ./karyon.py verify ./metrics_v2
{"ok": true, "merkle_root": "2b639de95e504b7f69ca58d20ed3646d38d0867254f512ae3b45331012e81586", ...}
$ ./metrics_v2
385
```

The output went cleanly from `110` (`2 × (1 + ... + 10)`) to `385` (`1² + ... + 10²`). Without being asked, Claude also noticed in its final notes a neat consequence of Karyon's dependency hashing: `sum_window` and `main` automatically received new content hashes because they depend on `score_item`, whereas `clamp` kept its original hash untouched.

![Zero-source binary patching unfolds one compressed function slice, propagates transitive Merkle hashes upward, and rebuilds a verified executable.](images/04-agent-zero-source-patch.png)

For Task 2 in the same session, Claude wrote a brand-new program (`coprime.krn`) to count ordered coprime pairs `(a, b)` with `1 <= a, b <= 200` using a pure recursive `gcd` with `pre`/`post` contracts. Having read `SPEC.md` (along with `karyon.py` CLI help and brief flag excerpts during Task 1), Claude wrote `coprime.krn`, compiled `coprime_bin` in `51.64 ms` (build time) with zero Karyon syntax, type, or effect errors, verified `"ok": true`, and printed `24463` (matching Python's `math.gcd`). Across both tasks, the 6 core Bash calls included 2 CLI/shell retries (checking an invalid `compile --help` subcommand and a zsh alias collision on `r()`).

```karyon
(mod coprime
  (fn gcd ((a i64) (b i64)) i64 ()
    (pre (> a 0))
    (pre (> b 0))
    (post (>= res 1))
    (let r (% a b))
    (if (== r 0) b (gcd b r)))

  (fn count_coprime ((n i64)) i64 ()
    (pre (> n 0))
    (post (>= res 1))
    (mut count 0)
    (for (a 1 (+ n 1))
      (for (b 1 (+ n 1))
        (if (== (gcd a b) 1) (set count (+ count 1)))))
    count)

  (fn main () i64 (io)
    (print_i64 (count_coprime 200))
    0))
```

To keep expectations grounded: this is a single-model feasibility demonstration on two small programs, not a controlled benchmark across multiple models or against C, Rust, or DWARF `-gembed-source`. (For full provenance, this live session ran against the earlier 2,390-byte `SPEC.md` and 1,963-line format-`2.0` `karyon.py` snapshot recorded in `agent_demo/transcript.md`; all three preserved historical binaries still pass `karyon verify` via its legacy format-`2.0` verification path.) And `karyon patch` is an **offline binary-to-binary rebuild** (extracting the embedded module AST, replacing the target function, typechecking, and recompiling via `clang`), not live patching of a running process in memory.

## Scaling Beyond Kernels: Linking Shared Objects and a Minimal HTTP Demo

A fair question is how Karyon connects to OS syscalls and existing C shared libraries (`.so`). Because Karyon lowers to LLVM IR using C-ABI calling conventions for `i64`, `double`, and pointer (`ptr`) types, C functions whose signatures fit those types can be declared directly via `(extern ...)`; typical POSIX functions that return 32-bit `int` or take C structs require a thin C shim.

In `ffi_demo/`, I built a minimal standalone FFI prototype (`karyon_ffi.py`) adding `(extern ...)`, `cstr` literals, and a `(net)` effect, compiled a thin POSIX socket shim (`libkaryon_net.so`), and compiled a minimal HTTP responder (`http_server.krn`) into a self-carrying ELF64 executable (`http_server_bin`, dynamically linked against `libkaryon_net.so` and `libc.so.6`). It handles live requests (`GET /` → `200 OK`, `GET /health` → `200 OK` JSON, other paths → `404 Not Found`), with 802 compressed bytes in `.karyon.ast`.

Here is the chromatin view an LLM sees when inspecting `http_server_bin`:

```karyon
(idx http_server #aa3c515e5c58 (libs -lkaryon_net)
  (extern tcp_listen ((port i64)) i64 (net) "krn_tcp_listen")
  (extern tcp_accept ((fd i64)) i64 (net) "krn_tcp_accept")
  (extern tcp_read ((fd i64) (buf buf_u8) (cap i64)) i64 (net write) "krn_tcp_read")
  (extern tcp_write_cstr ((fd i64) (body cstr)) i64 (net) "krn_tcp_write_cstr")
  (extern tcp_close ((fd i64)) i64 (net) "krn_tcp_close")
  (extern buf_starts_with ((buf buf_u8) (n i64) (prefix cstr)) i64 () "krn_buf_starts_with")
  (sig classify_route ((req buf_u8) (n i64)) i64 () (pre (>= n 0)) (post (&& (>= res 0) (<= res 2))) #6d64c95d)
  (sig response_for ((route i64)) cstr () #cb3aed9c)
  (sig handle_client ((cfd i64) (buf buf_u8) (cap i64)) i64 (net write) (pre (>= cfd 0)) (pre (> cap 0)) #76c4ded6)
  (sig serve ((port i64) (max_reqs i64)) i64 (alloc io net write) (pre (> port 0)) (pre (> max_reqs 0)) #aac17149)
  (sig main () i64 (alloc io net write) #9d5863d9))
```

In 12 lines, an agent sees which shared library is linked, which C symbols touch the network, and that `classify_route` and `response_for` are effect-free `()` and statically blocked from calling `(net)` or `(write)` operations. Two important caveats: foreign C symbols are a trust boundary (just like `extern "C"` in Rust), and `karyon_ffi.py` is a minimal standalone demo—it performs single-`read()`/single-`write()` prefix matching (not full HTTP/1.1 framing), exposes only `build`/`inspect` (no `verify`/`unfold`/`patch` or `SHF_ALLOC` digest), hashes canonical text directly without alpha-normalization, and typechecks `pre`/`post` contracts without emitting runtime contract traps.

### Stress-Testing at Larger Scale: A `foot`-Style Wayland Terminal Emulator (`kfoot`)

It's not hard to make small benchmarks that favor Karyon and self-carrying chromatin containers. To see where they actually bend or break on a real application, I wrote **`kfoot`**, a working [`foot`](https://codeberg.org/dnkl/foot)-like Wayland terminal emulator in Karyon. It's about 880 lines of code (**39 functions**, **22 C-ABI externs**) and is open-sourced under `kfoot/` in the repo. Only the low-level Wayland (`wayland-client`, `xdg-shell`, `wl_shm`), `xkbcommon`, FreeType2 glyph-alpha cache, and Linux `forkpty`/`poll` plumbing live in a thin 48 KB C shim (`libkfoot_sys.so`). Everything else (multi-byte UTF-8 decoding, VT100/xterm/CSI/OSC/ESC parsing, 16-color/256-color/24-bit truecolor SGR, 512-line scrollback ring, alternate screen buffer `?1049h`/`?1049l`, dirty-row tracking, keyboard encoding, and antialiased `XRGB8888` pixel blending) is written in Karyon and compiled (via an extended systems compiler, `kfc.py`, adding `buf_i64`, `cstr`, `(extern ...)`, `(sys)`, and bitwise `i64` ops) into a **71.6 KB** native `x86_64` self-carrying binary.

As the program grew from 3 functions to 39, two things got noticeably better:

- **Effect boundaries became genuinely informative:** Running `kfc.py inspect --agent ./kfoot` (or filtering with `--effect pure`) shows at a glance that all **13 color, palette, and pixel-blending functions** are strictly pure `()`, and all **20 VT100, UTF-8, cell-grid, scrollback, alternate-screen, and cell-rasterizer functions** carry only `(write)`, statically unable to touch Wayland, the PTY, or heap allocation. Only **6 boundary functions** (`render_frame`, `send3`, `send4`, `handle_key_event`, `term_resize`, plus `main` with `(alloc sys write)`) are permitted to invoke `(sys)` calls. For an agent auditing or patching a terminal emulator, knowing statically that `csi_dispatch` and `sgr_apply` cannot issue OS syscalls is real architectural leverage.
- **Zero-source patching held up on a real dynamically linked GUI binary:** Chromatin lazy unfolding paid off far more at larger scale. On our 4-function toy `metrics_bin`, unfolding one function read 23% of `.karyon.ast` (`74 / 321 B`). On 39-function `kfoot`, lazily unfolding `default_bg` via `os.pread` read just **42 of 9,667 compressed bytes (`0.43%`)**. Because `.karyon.prov` also stores `link_flags` (`-L... -lkfoot_sys -Wl,-rpath,...`), running `kfc.py patch ./kfoot default_bg bg_patch.krn -o ./kfoot_patched` rebuilt a working Wayland terminal binary with zero `.krn` source files and zero manual linker flags, passed all six Format-`2.2` integrity checks (`"ok": true`), and shifted the live PTY-rendered terminal from dark slate (`#14171F`) to deep emerald forest (`#0E1F1A`).

![kfoot running a live Linux PTY shell inside Karyon's LLVM -O3 antialiased XRGB8888 renderer: UTF-8 box drawing, bold/dim/underline/reverse, 16-color, 256-color ramp, 24-bit truecolor gradient, CSI cursor erase, and ?1049 alternate screen.](images/06-kfoot-terminal-dark.png)

![The exact same kfoot executable after a zero-source offline binary-to-binary patch (unfolding 42 of 9,667 compressed bytes in default_bg and replaying link_flags from .karyon.prov), shifting the background from #14171F to #0E1F1A.](images/07-kfoot-terminal-patched.png)

When I built `kfoot`, I also ran straight into two real container scaling bottlenecks that 3-function kernels had hidden. I fixed both directly in `kfc.py` (Format `2.2-sys`):

1. **Compact Binary + Zstd `.karyon.idx` (`KIDX` v2):** On `kfoot`, the original uncompressed JSON `.karyon.idx` section ballooned to **13,291 B** (and **16,260 B** once call-graph edges were added), outgrowing the entire `zstd -12` `.karyon.ast` section (**9,667 B**). Switching `.karyon.idx` to a compact binary encoding (`KIDX` v2: a 12-byte header, 1-byte type tags, 1-byte effect bitmasks, raw 32-byte binary SHA-256 hashes, `uleb128` varints, and integer-indexed call-graph adjacency lists) compressed in a single `zstd -12` frame shrank `.karyon.idx` from **16,260 B down to 2,868 B** (**5.67× smaller**; **4,054 B** raw binary), decoding via unbuffered `os.pread` in **`0.225 ms` median** while verifying every call-graph edge against `.karyon.ast`.
2. **Call-Graph-Scoped Inspection (`--scope <symbol> --depth <N>`):** An unscoped `inspect --agent ./kfoot` dumps all 39 functions and 22 externs for **2,354 BPE tokens**—already 5.5× smaller than full `kfoot.krn` source (`12,910` tokens) and **120× smaller** than `objdump -d` disassembly of `.text` (`281,559` tokens; even `main` alone after LLVM `-O3` inlining hits `215,945` tokens). At 500+ functions, dumping every signature still blows up context. Storing the static call graph inside `KIDX` v2 lets an agent query only the local dependency neighborhood: `inspect --agent ./kfoot --scope sgr_apply --depth 1` returns just **7 of 39 functions and 0 of 22 externs** (**478 BPE tokens**, **27× smaller** than full source and **589× smaller** than `.text` disassembly), annotated with exact `(calls ...)` and `(callers ...)` edges:

```karyon
(idx kfoot #55f4d2ff846f (scope sgr_apply depth=1 shown=7/39_fns 0/22_externs)
  (sig default_fg () i64 () (callers term_reset sgr_apply term_resize main) #82c460c5)
  (sig default_bg () i64 () (callers term_reset sgr_apply render_cell render_frame term_resize main) #4e258edd)
  (sig clamp_i64 ((v i64) (lo i64) (hi i64)) i64 () (pre (<= lo hi)) (post (&& (>= res lo) (<= res hi))) (callers xterm256_rgb scroll_up_region scroll_down_region insert_chars delete_chars swap_alt_screen sgr_apply csi_dispatch term_feed_byte handle_key_event term_resize main) #3bbb470a)
  (sig ansi16_rgb ((idx i64)) i64 () (pre (&& (>= idx 0) (< idx 16))) (callers xterm256_rgb sgr_apply) #4af24919)
  (sig xterm256_rgb ((idx i64)) i64 () (calls ansi16_rgb clamp_i64 cube_level) (callers sgr_apply) #a920056c)
  (sig sgr_apply ((st buf_i64) (params buf_i64)) void (write) (calls ansi16_rgb clamp_i64 default_bg default_fg xterm256_rgb) (callers csi_dispatch) #81c59b30)
  (sig csi_dispatch ((st buf_i64) (cells buf_i64) (alt_cells buf_i64) (sb_cells buf_i64) (dirty buf_u8) (params buf_i64) (fb i64)) void (write) (calls clamp_i64 clear_cells_range clear_row csi_param delete_chars insert_chars scroll_down_region scroll_up_region sgr_apply swap_alt_screen) (callers term_feed_byte) #1057204f))
```

Porting real application code also kept me honest about Karyon's own limits as a toy language: lacking named `struct`s, `enum`s, `match`, `i32`, and C-struct ABI types forced terminal state into raw integer slots (like `(get st 11)` for `vt_state`), deep nested `(if ...)` chains caused our one paren-count syntax bug, and a 360-line C shim was still needed to talk to Wayland. Real applications belong in a strong, memory-safe systems language like Rust or Rattle carrying this exact chromatin container.

## Discussion: Applying This to Rust, and Where Anthropic's Rattle Fits In

Given what we've seen of Karyon's container, its numbers, and the way it handles live agents, two obvious questions come up: *why bother inventing a new language instead of just compressing `main.c` and bolting it onto a C binary?* And even better: *what happens if we apply Karyon's three-section container directly to memory-safe Rust, and how does that compare to Anthropic's new Rattle language?*

### 1. Karyon's 3-Section Container vs. Plain `.src.zst`

The first of these questions corresponds to the baseline labeled `C .src.zst Δ` in the benchmark table above. The `.src.zst` section is not a standard ELF section, but rather an arbitrary name for the simplest way of doing this yourself: compress `main.c` using Zstandard at the same compression level (`zstd -12 main.c -o main.c.zst`) and add it to the binary as a non-loadable section (`objcopy --add-section .src.zst=main.c.zst`).

Plain `.src.zst` is certainly much smaller (`+400` to `+536` bytes on disk, compared to Karyon's `+2,000` to `+2,712` bytes) and works right now with existing C toolchains. The downside is that you can't randomly access individual functions inside a single monolithic compressed frame, so an agent still has to decompress and parse C to look at signatures or compare functions, and there is no built-in digest linking the attached text to the executable's `SHF_ALLOC` sections. Karyon's extra `1.6–2.2 KB` buys a seekable pre-parsed interface index (`.karyon.idx`), per-function compressed byte slices (`.karyon.ast`) for lazy chromatin unfolding, 256-bit alpha-normalized semantic content hashes, explicit effect/contract headers, and `SHF_ALLOC` section-digest verification (`.karyon.prov`).

### 2. Experiment: Applying Karyon's Container Directly to Memory-Safe Rust

Since Karyon's container doesn't require a new language, I ran an experiment in `rust_demo/karyon_rs.py` packing standard `rustc -C opt-level=3 -C target-cpu=native` Linux binaries with the same three non-`ALLOC` ELF64 sections (`.karyon.idx`, `.karyon.ast`, `.karyon.prov`), unbuffered `os.pread` lazy seeking, single-frame `zstd` slices, `SHF_ALLOC` section digests, and source-less binary-to-binary `patch` rebuilds via `rustc`.

Running `karyon_rs.py` on a Rust port of `metrics` (`rust_demo/metrics.rs`) worked end to end with zero `.rs` source files on disk:

```bash
$ python3 rust_demo/karyon_rs.py inspect --agent ./metrics_rs_v1
(idx-rust metrics #9abf46eefe7e
  (sig clamp (x: i64, lo: i64, hi: i64) -> i64 () #a39f2b33)
  (sig score_item (x: i64) -> i64 () #c3cefe60)
  (sig sum_window (n: i64) -> i64 () #dc7a42e8)
  (sig main () -> () (io) #5b0f94c0))
```

Unfolding `score_item` read just **51 of 327 compressed bytes**, patching `x * 2` → `x * x` rebuilt and verified a new memory-safe Rust binary (`110` → `385`), and running the same container across our three Rust benchmarks produced striking footprint numbers:

| Rust Binary (`rustc -O3`) | Clean ELF Size | Karyon Disk Δ | `.ast` zstd | `inspect --agent` (128K BPE) | `inspect` `os.pread` |
|---|---:|---:|---:|---:|---:|
| `sieve.rs` (`348513`) | 4,354,432 B | **+1,328 B** (0.03%) | 393 B | **96 tokens** | 0.047 ms |
| `mandelbrot.rs` (`108635`) | 4,354,624 B | **+1,392 B** (0.03%) | 440 B | **110 tokens** | 0.045 ms |
| `matmul.rs` (`3382138.612070`) | 4,382,848 B | **+2,128 B** (0.05%) | 642 B | **180 tokens** | 0.058 ms |

For a `4.35–4.38 MB` statically linked Rust executable, the self-carrying chromatin container adds **less than 0.05%** to disk size, reads the chromatin index in `0.045–0.058 ms` without even touching `.text`, and keeps Rust's full borrow-checker memory safety. Compared to Karyon the language, there is an honest trade-off: `karyon_rs.py`'s effect tags (`alloc`, `write`, `io`, `unsafe`) are local heuristic scans rather than compiler-enforced transitive effect subtyping, its per-function hashes are whitespace-normalized SHA-256 rather than alpha-normalized SCC dependency hashes, and this prototype handles single-file `rustc` programs rather than multi-crate `Cargo.toml` dependency graphs (which would need bundled crate sources or a `snapshot_uri`). Still, it shows that self-carrying chromatin containers are immediately practical for real Rust binaries.

### 3. Where Anthropic's Rattle Fits In (and a Live Karyon + AnTT Prototype)

Speaking of Rust-inspired languages for the AI era, on December 17, 2026, Anthropic open-sourced [Rattle](https://github.com/anthropics/rattle) (an unmaintained, Apache-2.0 research preview). Rattle is a three-part verification stack: a Rust-like, dependently typed systems language (`rattle/`) with `requires`/`ensures` contracts, a custom predicative Cartesian cubical proof assistant (`antt/`, Anthropic Type Theory), and a formal `x86-64` Linux processor model (`x86-model/`). A normal build fails unless a machine-checked proof guarantees that the compiled code satisfies its contracts all the way down to machine-code bytes.

Rattle and Karyon turn out to be **complementary halves of the same AI-software lifecycle**:

- **Rattle** attacks **build-time formal verification**: when AI agents generate thousands of lines of code faster than humans can audit them, Rattle shifts oversight from line-by-line review to reviewing high-level mathematical contracts and letting `AnTT` prove the implementation matches.
- **Karyon** attacks **deployed-binary lifecycle and navigation**: once a fast native executable is compiled and deployed, how does an agent inspect its interfaces, lazily unfold a single function, verify integrity against `.text`, and evolve it without hunting down an external source tree?

To see how these two halves combine in practice, I compiled Anthropic's actual `antt` proof assistant from `anthropics/rattle` and added a fourth non-`ALLOC` ELF section to Karyon's container in `rattle_demo/karyon_rattle.py`, named **`.karyon.proof`**. This section holds `zstd`-compressed `.antt` specification and proof modules alongside `.karyon.idx`, `.karyon.ast`, and `.karyon.prov`. (Since bootstrapping Rattle's full 5-stage self-hosted compiler takes 4 to 6 hours on 32 GiB RAM, this prototype runs Anthropic's actual `antt check` kernel for proof gating and re-checking while lowering contract-stripped `.rt` bodies via `rustc -O3`; `.antt` theorems are genuinely machine-checked, whereas MIR-to-`x86_64` lowering refinement requires the full bootstrapped Rattle backend.)

Inspecting the resulting 4-section binary (`metrics_rattle_v1`, `+2,728 B` / `0.06%` disk overhead on a `4.35 MB` executable) via unbuffered `os.pread` takes `0.144 ms` and **229 BPE tokens**:

```bash
$ python3 rattle_demo/karyon_rattle.py inspect --agent ./metrics_rattle_v1
(idx-rattle metrics #ast:34a53fd90ecd #proof:a02916624003
  (sig clamp (x: u64, lo: u64, hi: u64) -> u64 #[total] (requires {lo ≤ hi}) (ensures {lo ≤ result × result ≤ hi}) (panics_only_if {⊥}) #6cce54a7)
  (sig score_item (x: u64) -> u64 #[total] (ensures {result ≡ specs.score_item x}) (panics_only_if {⊥}) #1af23fdb)
  (sig sum_window (n: u64) -> u64 #[total] (ensures {result ≡ specs.sum_window n}) (panics_only_if {⊥}) #8c085194)
  (sig main () -> () #5b0f94c0)
  (proof Lib.antt 310B #3869e1e3))
```

Two details stood out immediately in the live run:

1. **Standalone proof re-verification directly from the binary:** Running `verify --recheck-proofs` with zero source files on disk unpacked `.karyon.proof` (`310 B` compressed) and re-ran Anthropic's real `antt` kernel in **`264.57 ms`** (`"ok": true`).
2. **Proof-gated binary patching:** When I tried to patch `score_item` from `x * 2` to `x * x` while leaving the embedded theorem `sum_window 10 ≡ 110` untouched, Anthropic's `antt` kernel blocked the rebuild loudly (`TypeMismatch: expected Path ℕ 385 110, found Path ℕ 385 385`). Updating the theorem to `sum_window 10 ≡ 385` passed `antt check` in **`270.79 ms`**, rebuilt and verified `metrics_rattle_v2` (`recheck: 273.38 ms`), and printed **`385`**.

Ideally we'd have a language (like Rust or Rattle) that's formally verified and memory-safe, compiling to a format-agnostic self-carrying chromatin binary (ELF, PE/COFF, Mach-O, or WebAssembly), with contracts and hashes in `karyon.idx`, native source slices in `karyon.ast` that can be lazily unfolded, and proof modules in `karyon.proof` alongside runtime-plane digests in `karyon.prov`.

![The same self-carrying chromatin container transfers across Karyon, memory-safe Rust, and proof-carrying Rattle binaries with live AnTT proof gating.](images/05-rust-rattle-proof-container.png)

### 4. How This Scales to Full Languages (and What Language the LLM Patches In)

Now that we've moved past the toy language Karyon, a natural question comes up: *suppose we embed a self-carrying chromatin container inside an actual Rust or Rattle program—what language is the LLM expected to read and write patches in?*

The short answer is **the binary's own native language, not Karyon**. The chromatin container doesn't care what language is used: `.karyon.prov` declares `"language": "rust"` or `"language": "rattle+antt"` along with the compiler toolchain and flags, and `.karyon.ast` holds slices written in that native language:

- **For a Rust chromatin binary**, `inspect --agent` shows the Rust signatures (e.g., `fn score_item(x: i64) -> i64`), `unfold` returns ordinary Rust source code, and the LLM writes its patch in **ordinary Rust**, which `rustc` or `cargo` then typechecks, borrow-checks, and compiles into the new native binary.
- **For a Rattle chromatin binary**, `inspect --agent` shows the Rattle signatures along with `requires`/`ensures` contracts and proof-module hashes, `unfold` gives you the Rattle `.rt` function (and, if needed, the `.antt` proof slice from `.karyon.proof`), and the LLM writes its patch in **Rattle + AnTT**, which must pass the `antt` proof kernel before an executable is rebuilt.

What changes when you scale from a single-file demo to a multi-crate production Rust or Rattle codebase? Three practical pieces complete the picture:

1. **Item-level indexing and call-graph filtering:** Unlike our toy examples, real Rust and Rattle codebases include `struct`/`enum` definitions, `trait`s, `impl` blocks, and macros alongside `fn` items. We wouldn't want to drop 5,000 signatures into an agent's context window all at once. Instead, the `.karyon.idx` section stores an item-level index plus a lightweight call-graph/module-graph adjacency list so `inspect --agent --scope <module-or-symbol>` opens only the relevant neighborhood (just as eukaryotic chromatin opens a single regulatory region rather than an entire chromosome).
2. **Build manifests and external dependency snapshots:** Small build manifests (`Cargo.toml` + `Cargo.lock`, or Bazel build targets) can live inside `.karyon.prov` so the binary can be rebuilt offline with the exact same compiler flags and crate versions, while large third-party crates stay out of the binary and resolve via content-addressed `snapshot_uri` pointers.
3. **Why Karyon the toy language still matters:** Karyon gave me a clean, self-contained testbed (1,018 tokens, with compiler-enforced static effects and scope-safe alpha-normalized hashing) to build, test, and benchmark self-carrying chromatin containers end to end without modifying `rustc` or bootstrapping a 5-stage compiler first. In the real world, the container architecture is what matters, and LLMs simply read and patch in whatever strong systems language the binary was written in.

## Closing Thoughts: Why Cross-Disciplinary Thinking Excites Me

Billions of years of biological evolution—with eukaryotic cells refining nuclei and chromatin packing—point to a remarkably durable engineering pattern. You don't tinker with the folded-up machine when you want to make improvements. You carry the compressed genome right inside the cell, keep most of it neatly folded away until regulatory indexes point to the exact gene you need, and rebuild fast native machinery from blueprints transcribed out of the nucleus.

What excites me most about this project isn't any single benchmark row or S-expression rule, but what happens when we step outside computer science and borrow ideas that other disciplines worked hard to develop. Biology solved blueprint co-packaging and selective chromatin unfolding. Chemistry wrestled with canonical graph hashing and generative validity. Coding theory gave us the vocabulary to see why static constraints help catch structural slips from stochastic models before execution. Merging those insights back into systems engineering—whether through an experimental language like Karyon, language-agnostic self-carrying containers for Rust, or formally verified toolchains like Rattle—feels like one of the most promising directions in AI-era software research.

## Appendix: Prompt-Ready Container & Language Specifications

If you'd like to drop a coding agent directly into a directory with a self-carrying chromatin binary and **zero helper scripts**, paste `CONTAINER_SPEC.md` (8,471 bytes; 2,631 real BPE tokens, including Format `2.2-sys` binary `KIDX` v2 and call-graph scoping) into its prompt. Below it is the complete prompt-ready Karyon language spec (`SPEC.md`; 3,762 bytes; 1,274 real BPE tokens, including `kfc.py` systems extensions). You can also experiment live in **KaryonDbg** above.

<details>
<summary>Expand Complete Self-Carrying Chromatin Container Specification (CONTAINER_SPEC.md — 2,631 BPE tokens)</summary>

```text
# Self-Carrying Chromatin Container Specification (Format 2.1 / 2.2-sys)
Embeds four non-loadable (0 B runtime RAM) logical sections inside any executable:
  karyon.idx   (JSON or KIDX v2 binary+zstd) — Seekable interface index + call graph + slice pointers
  karyon.ast   (bytes) — Concatenated single-frame zstd-12 UTF-8 source slices
  karyon.proof (bytes) — Optional concatenated single-frame zstd-12 proof modules
  karyon.prov  (JSON)  — Provenance, Merkle root(s), runtime-plane SHA-256 digest

Format Bindings:
  ELF64 (Linux/BSD, ref impl):  .karyon.* sections with SHF_ALLOC=0 (sh_addr=0)
  PE/COFF (Windows):            IMAGE_DIRECTORY_ENTRY_DEBUG (AddressOfRawData=0)
                                or structured non-mapped trailing overlay
  Mach-O (macOS/iOS):           LC_NOTE commands (data_owner[16], offset, size)
  WebAssembly (Browser/WASI):   Custom Sections (section id = 0)

KIDX v2 Binary Index (Format 2.2-sys):
  12-byte header (<4sBBHI: "KIDX", v2, flags=1 zstd-12, resv=0, raw_len) + dense binary table
  (1-byte type tags, effect bitmasks, raw 32-byte SHA-256, uleb128, integer call-graph edges)
  enabling --scope <symbol> --depth <N> and --effect <pure|alloc|write|io|sys> queries.

Full 8,471-byte wire spec: https://github.com/originsec/karyon/blob/main/CONTAINER_SPEC.md
```

</details>

<details>
<summary>Expand Complete Karyon Language Specification (SPEC.md — 1,274 BPE tokens)</summary>

```text
# Karyon Language Spec (Canonical S-Expression Systems Language)
Write exactly one top-level module: (mod <name> <fn>...)
Comments start with ';' to end of line. No infix operators, no implicit casts.
Identifiers match [A-Za-z_][A-Za-z0-9_]* and must not be reserved keywords/types/ops/builtins.

## Function Definition
  (fn <name> ((<param> <type>)...) <ret_type> (<effect>...)
    [(pre <pure_bool_expr>)...]
    [(post <pure_bool_expr>)...]   ; 'res' binds to return value (non-void fns)
    <expr>...)                     ; last expr is implicit return value

## Types & Effects
  Value types: i64 | f64 | u8 | bool | buf_u8 | buf_f64  (void is return-only)
  Effects:     () = pure | (alloc) | (write) | (io) | any subset e.g. (alloc write io)
  Rule:        Calling g from f requires effects(g) subset of effects(f).
               Contracts (pre/post) must be strictly pure () bool expressions
               (no let/mut/set/while/for/do/ret or effectful calls).

## Literals & Bindings
  Ints: 42, -7 (signed 64-bit i64) | Floats: 0.0, 3.14, 1e-5 (finite f64) | Bools: true, false
  (let x [<type>] <expr>)   ; immutable local (type inferred if omitted)
  (mut x [<type>] <expr>)   ; mutable local (type inferred if omitted)
  (set x <expr>)            ; mutate a 'mut' local (returns void)

## Operators & Explicit Casts
  All binary ops require matching operand types.
  Arith (i64|f64; % is i64 only): (+ a b) (- a b) (* a b) (/ a b) (% a b)
  Order (i64|f64|u8 -> bool):     (< a b) (<= a b) (> a b) (>= a b)
  Eq (i64|f64|u8|bool -> bool):   (== a b) (!= a b)  ; buffers are not comparable
  Logic (short-circuit bool):     (&& a b) (|| a b) (! a)
  Unary / Casts: (neg x) (i2f x) (f2i x) (i2u8 x) (u82i x)

## Control Flow
  (if <bool> <then>)               ; 1-branch if always has type void
  (if <bool> <then> <else>)        ; value expr if branches share non-void type (or a branch returns)
  (while <bool> <expr>...)
  (for (<var> <start> <end> [<step>]) <expr>...) ; i64 [start, end), default step 1 (step 0 = 0 iters, neg/overflow-safe)
  (do <expr>...)                   ; lexical block, returns last expr
  (ret [<expr>])                   ; early return (runs post contracts in Tier 0)

## Buffers, I/O & Unchecked Operations
  (new_u8 <len_i64>) -> buf_u8            ; zeroed calloc [requires: alloc] (null unchecked)
  (new_f64 <len_i64>) -> buf_f64          ; zeroed calloc [requires: alloc] (null unchecked)
  (free <buf>) -> void                    ; [requires: alloc] (use-after-free/double-free unchecked)
  (get <buf> <idx_i64>) -> u8|f64         ; element read (bounds unchecked)
  (put <buf> <idx_i64> <val>) -> void     ; element write (bounds unchecked) [requires: write]
  (print_i64 <i64>) | (print_f64 <f64>)   ; [requires: io]
  Unchecked UB/poison: i64 / and % by 0 (f64 / follows IEEE-754), INT64_MIN / -1,
  INT64_MIN % -1, and out-of-range/NaN f2i (LLVM fptosi poison).

## Entrypoint & Function Calls
  (fn main () i64 (<effects>) ... 0)      ; or (fn main () void (<effects>) ...)
  Call any function with (<fn_name> <arg1> <arg2> ...)

## Systems Extensions (kfc.py — Format 2.2-sys)
  Extra types:   buf_i64 (typed 64-bit int buffer) | cstr (NUL-terminated UTF-8 string literal "...")
  Hex i64 lits:  0x14171F, -0x10 (signed 64-bit i64)
  Extra effects: (sys) for OS/Wayland/PTY/FFI calls (statically isolated from pure () and (write) fns)
  Bitwise i64:   (band a b) (bor a b) (bxor a b) (shl a b) (shr a b) (ashr a b) (bnot a)
  buf_i64 ops:   (new_i64 <len>) -> buf_i64 [alloc] | (get/put/free) work uniformly on buf_i64
  C-ABI FFI:     (extern <name> ((<p> <type>)...) <ret_type> (<effects>...) "<c_symbol>")
                 Link flags are persisted in .karyon.prov so offline binary `patch` replays them.
```

</details>
