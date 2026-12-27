# Live Spec-Only Claude Code Agent Demo Transcript (Zero Helper Scripts)

- **Agent**: Claude Code (`claude-opus-5-6`, `--effort medium`, `--print`)
- **Workspace**: `/tmp/karyon_speconly_demo` containing **only** `metrics_rs_bin` (compiled Rust chromatin binary, prints `110`) and `CONTAINER_SPEC.md` (7,435 bytes; 2,303 real 128K BPE tokens). **Zero `.py` helper scripts, zero `.rs` source files, zero Git repo.**
- **Session metrics**: 5 Bash commands, 0 retries, 0 errors, 53.3 s wall time.
- **Independent verification**: `python3 rust_demo/karyon_rs.py verify metrics_rs_v2` returned `{"ok": true}` across all 6 integrity checks (`non_alloc_flags_ok`, `alloc_sections_digest_ok`, `target_arch_ok`, `slices_single_frame_ok`, `ast_merkle_verified`, `idx_matches_ast`).

## Full Tool Interaction Trace

### Step 1: `List files, read the spec, check toolchain`
```bash
cd /tmp/karyon_speconly_demo; ls -la; cat CONTAINER_SPEC.md; which rustc objcopy zstd python3; python3 -V; python3 -c 'import zstandard;print(zstandard.__version__)'; python3 -c 'import compression.zstd as z;print(z.zstd_version)'
```
```text
# Self-Carrying Chromatin Container Specification (Format 2.1)

A **self-carrying chromatin container** embeds a compact, seekable semantic interface index, independently compressed per-function source slices, optional formal proof slices, and a runtime-plane integrity digest directly inside a compiled binary, using **non-loadable** (non-mapped) auxiliary storage so the OS/VM loader incurs **zero runtime RAM overhead**.

## 1. Format-Agnostic Logical Model (Four Non-Loadable Sections)
Every chromatin container carries three mandatory logical sections plus one optional proof section:

- `karyon.idx` (JSON) — Seekable interface index: format version, language, module name, Merkle root(s), item order, optional preamble slice pointer, and per-item signatures, types, effects/contracts, 256-bit content hashes, and exact `(ast_offset, ast_zstd_len)` byte slices.
- `karyon.ast` (raw bytes) — Concatenation of independently compressed **single-frame Zstandard (`zstd`)** UTF-8 source slices (optional preamble slice + one slice per function). Independent framing allows lazy unfolding of one function without decompressing siblings.
- `karyon.proof` (raw bytes, optional) — Concatenation of independently compressed single-frame `zstd` formal proof modules (e.g., `.antt` modules).
- `karyon.prov` (JSON) — Provenance & runtime-plane integrity metadata: format, language, module, Merkle root(s), runtime-plane SHA-256 digest, target architecture, compiler version/flags, embedded byte counts, and `snapshot_uri`.

### Container Format Bindings
- **ELF64 (Linux/BSD — native reference implementation):** Sections `.karyon.idx`, `.karyon.ast`, `.karyon.proof`, `.karyon.prov` with `SHF_ALLOC` (0x2) **unset** (`sh_addr = 0`, outside `PT_LOAD`). Added via `objcopy --add-section <sec>=<file> --set-section-flags <sec>=contents,readonly`.
- **PE/COFF (Windows):** Non-mapped `IMAGE_DIRECTORY_ENTRY_DEBUG` entries (`AddressOfRawData = 0`, non-zero `PointerToRawData`) or a structured non-mapped trailing overlay outside `SizeOfImage` (0 B VA/RAM overhead).
- **Mach-O (macOS/iOS):** Non-mapped `LC_NOTE` load commands (`data_owner[16]` set to `"karyon.idx"`, `"karyon.ast"`, `"karyon.proof"`, `"karyon.prov"` with `(offset, size)`; ignored by `dyld`, covered by `codesign`).
- **WebAssembly (Browser/WASI — live web implementation):** Custom Sections (`section id = 0`) named `karyon.idx`, `karyon.ast`, `karyon.proof`, `karyon.prov` (ignored at instantiation per Wasm spec).

## 2. ELF64 Wire Specification (Formats `2.1`, `2.1-rust`, `2.1-rattle`)

### A. Unbuffered Lazy Access (`inspect` & `unfold`)
Open the binary unbuffered (`open(path, "rb", buffering=0)`) and use `os.pread(fd, size, offset)` so `.text` and unread slices are never read into memory:
1. Read the 64-byte ELF64 header: verify magic `\x7fELF`, class `2` (64-bit), little-endian `1`. Extract `e_machine` (`<H` at 18), `e_shoff` (`<Q` at 40), `e_shentsize` (`<H` at 58), `e_shnum` (`<H` at 60), `e_shstrndx` (`<H` at 62).
2. Read the section header table (`e_shnum * e_shentsize` bytes at `e_shoff`). Each 64-byte `Elf64_Shdr` unpacks as `<IIQQQQIIQQ`: `(sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_addralign, sh_entsize)`.
3. Read `.shstrtab` (header `e_shstrndx`) to resolve null-terminated section names.
4. **Inspect:** `pread` only `.karyon.prov` and `.karyon.idx` (never `.text` or `.karyon.ast`).
5. **Lazy Unfold:** Locate the target function entry in `.karyon.idx`, issue one `pread(fd, ast_zstd_len, ast_sh.sh_offset + ast_offset)`, and decompress that exact single `zstd` frame (`compression.zstd` in Python 3.14+ or `zstd -d`).

### B. Exact Runtime-Plane Digest (`alloc_sections_sha256`)
Compute SHA-256 over every ELF64 section in **section-table order** (`idx_i = 0, 1, ...`) where `(sh_flags & 0x2) != 0` (`SHF_ALLOC`):
```text
for idx_i, sec in enumerate(section_table):
  if (sec.sh_flags & 0x2) != 0:
    sha256.update(pack("<I", idx_i))
    sha256.update(sec.name.encode("utf-
```

### Step 2: `Create ELF reader and inspect prov/idx only`
```bash
cd /tmp/karyon_speconly_demo; command ls -la . ; mkdir -p .work
cat > .work/k.py <<'E'
import os,json,hashlib,re
from struct import pack,unpack,unpack_from
from compression import zstd
sha=lambda b:hashlib.sha256(b if isinstance(b,bytes) else b.encode()).hexdigest()
ARCH={62:"x86_64",183:"aarch64",243:"riscv64"}
class Elf:
    def __init__(s,path):
        s.f=open(path,"rb",buffering=0); s.fd=s.f.fileno(); s.log=[]
        h=s.pread(64,0,"ehdr"); assert h[:6]==b"\x7fELF\x02\x01"
        s.machine,=unpack_from("<H",h,18); off,=unpack_from("<Q",h,40)
        es,n,si=unpack_from("<HHH",h,58); assert es==64
        t=s.pread(n*es,off,"shdrs"); R=[unpack_from("<IIQQQQIIQQ",t,i*es) for i in range(n)]
        st=s.pread(R[si][5],R[si][4],".shstrtab")
        s.secs=[(st[r[0]:st.index(b"\0",r[0])].decode(),)+r[1:] for r in R]
    def pread(s,n,o,what):
        b=os.pread(s.fd,n,o); assert len(b)==n; s.log.append((what,n)); return b
    def sec(s,name):
        m=[x for x in s.secs if x[0]==name]; assert len(m)==1,(name,len(m))
        assert m[0][2]&2==0 and m[0][3]==0,name; return m[0]
    def read(s,name): x=s.sec(name); return s.pread(x[5],x[4],name)
    def slice(s,o,n,what): return s.pread(n,s.sec(".karyon.ast")[4]+o,what)
def alloc_digest(e):
    h=hashlib.sha256()
    for i,x in enumerate(e.secs):
        if x[2]&2:
            h.update(pack("<I",i)+x[0].encode()+b"\0"+pack("<IQQ",x[1],x[3],x[5]))
            if x[1]!=8: h.update(e.pread(x[5],x[4],x[0]))
    return h.hexdigest()
def norm(s):
    L=(re.sub(r"\s+"," ",re.sub(r"//.*","",l).strip()) for l in s.split("\n"))
    return "\n".join(l for l in L if l)
def merkle(pre,pairs):
    return sha(json.dumps({"preamble_sha256":sha(norm(pre)),"functions":sorted(map(list,pairs))},separators=(",",":")))
def unz(b):  # exactly one frame, nothing trailing
    d=zstd.ZstdDecompressor(); r=d.decompress(b); assert d.eof and not d.unused_data; return r.decode()
E
cat > .work/inspect.py <<'E'
import sys; from k import *
e=Elf(sys.argv[1]); p=json.loads(e.read(".karyon.prov")); i=json.loads(e.read(".karyon.idx"))
print(json.dumps(p,indent=1)); print(json.dumps(i,indent=1))
for x in e.secs:
    if x[0].startswith(".karyon"): print(x[0],"flags",x[2],"addr",x[3],"size",x[5])
print("arch",ARCH[e.machine]==p["target_arch"]); print("preads",e.log)
E
python3 .work/inspect.py metrics_rs_bin; rustc --version
```
```text
total 4264
drwxrwxrwx   2 depmod depmod      80 Dec 27 22:32 .
drwxrwxrwt 601 root   root     13760 Dec 27 22:51 ..
-rw-r--r--   1 depmod depmod    7435 Dec 27 22:32 CONTAINER_SPEC.md
-rwxr-xr-x   1 depmod depmod 4355544 Dec 27 22:32 metrics_rs_bin
{
 "format": "2.1-rust",
 "language": "rust",
 "module": "metrics",
 "merkle_root": "9abf46eefe7eb6330d8c10c13e3ad9134ca9c052df1e642b1d992f6d60e22774",
 "alloc_sections_sha256": "1d95db9b0a05329ba21d7439087a36503b4b6e7a9849a964769a8e57d9f53166",
 "rustc": "rustc 1.97.1 (8bab26f4f 2026-07-14)",
 "target_arch": "x86_64",
 "opt_flags": [
  "-C",
  "opt-level=3",
  "-C",
  "target-cpu=native"
 ],
 "ast_embedded": true,
 "ast_raw_bytes": 368,
 "ast_zstd_bytes": 327,
 "snapshot_uri": "karyon+rust://merkle/9abf46eefe7eb6330d8c10c13e3ad9134ca9c052df1e642b1d992f6d60e22774"
}
{
 "format": "2.1-rust",
 "language": "rust",
 "module": "metrics",
 "merkle_root": "9abf46eefe7eb6330d8c10c13e3ad9134ca9c052df1e642b1d992f6d60e22774",
 "preamble_slice": {
  "ast_offset": 0,
  "ast_zstd_len": 9
 },
 "order": [
  "clamp",
  "score_item",
  "sum_window",
  "main"
 ],
 "functions": [
  {
   "name": "clamp",
   "hash": "a39f2b33236ca68dcca50e65dbe586b2d729b18b205e6262f7eeffd7fb160011",
   "signature": "fn clamp(x: i64, lo: i64, hi: i64) -> i64",
   "params": "x: i64, lo: i64, hi: i64",
   "ret": "i64",
   "unsafe": false,
   "inferred_effects": [],
   "ast_offset": 9,
   "ast_zstd_len": 91
  },
  {
   "name": "score_item",
   "hash": "c3cefe60704ac75b4b9979ff68b685ab8b6556fb6a10c938b5bdbf339f72d877",
   "signature": "fn score_item(x: i64) -> i64",
   "params": "x: i64",
   "ret": "i64",
   "unsafe": false,
   "inferred_effects": [],
   "ast_offset": 100,
   "ast_zstd_len": 51
  },
  {
   "name": "sum_window",
   "hash": "dc7a42e882f9496c3d7f933ebcdaa334added39cc08e56b675c7638a8d4d5a49",
   "signature": "fn sum_window(n: i64) -> i64",
   "params": "n: i64",
   "ret": "i64",
   "unsafe": false,
   "inferred_effects": [],
   "ast_offset": 151,
   "ast_zstd_len": 118
  },
  {
   "name": "main",
   "hash": "5b0f94c06d7bdd238253b7ee90cf0cc31e55aaccf2cf5cf714598a22fc6ba8fb",
   "signature": "fn main() -> ()",
   "params": "",
   "ret": "()",
   "unsafe": false,
   "inferred_effects": [
    "io"
   ],
   "ast_offset": 269,
   "ast_zstd_len": 58
  }
 ]
}
.karyon.ast flags 0 addr 0 size 327
.karyon.idx flags 0 addr 0 size 1222
.karyon.prov flags 0 addr 0 size 521
arch True
preads [('ehdr', 64), ('shdrs', 2816), ('.shstrtab', 449), ('.karyon.prov', 521), ('.karyon.idx', 1222)]
rustc 1.97.1 (8bab26f4f 2026-07-14)
```

### Step 3: `Unfold score_item alone, then fully verify original`
```bash
cd /tmp/karyon_speconly_demo
cat > .work/unfold.py <<'E'
import sys; from k import *
e=Elf(sys.argv[1]); i=json.loads(e.read(".karyon.idx"))
f=next(f for f in i["functions"] if f["name"]==sys.argv[2])
s=unz(e.slice(f["ast_offset"],f["ast_zstd_len"],"slice:"+f["name"]))
print(repr(s)); print(s); print("hash ok",sha(norm(s))==f["hash"])
print("ast bytes read",f["ast_zstd_len"],"of",e.sec(".karyon.ast")[5]); print("preads",e.log)
E
cat > .work/verify.py <<'E'
import sys; from k import *
e=Elf(sys.argv[1]); p=json.loads(e.read(".karyon.prov")); i=json.loads(e.read(".karyon.idx"))
def ck(n,c): print("ok  " if c else "FAIL",n); bad.append(n) if not c else None
bad=[]
ks=[x[0] for x in e.secs if x[0].startswith(".karyon")]
ck("sections unique, non-ALLOC, addr 0",sorted(ks)==[".karyon.ast",".karyon.idx",".karyon.prov"]) # sec() asserts flags
x=[e.sec(k) for k in ks]
hd=e.pread(64,0,"ehdr"); po,=unpack_from("<Q",hd,32); ps,pn=unpack_from("<HH",hd,54)
ph=[unpack("<IIQQQQQQ",e.pread(ps,po+j*ps,"phdr")) for j in range(pn)]
ck("outside every PT_LOAD",all(not(h[0]==1 and s[4]<h[2]+h[5] and h[2]<s[4]+s[5]) for h in ph for s in x))
ck("target_arch",ARCH[e.machine]==p["target_arch"])
ck("alloc_sections_sha256",alloc_digest(e)==p["alloc_sections_sha256"])
fs=i["functions"]; sl=[(i["preamble_slice"]["ast_offset"],i["preamble_slice"]["ast_zstd_len"])]+[(f["ast_offset"],f["ast_zstd_len"]) for f in fs]
pos=0; cont=True
for o,n in sorted(sl): cont&=o==pos and n>0; pos=o+n
ck("slices partition ast",cont and pos==e.sec(".karyon.ast")[5]==p["ast_zstd_bytes"])
src=[unz(e.slice(o,n,"slice")) for o,n in sl]; ck("single zstd frames",True)
ck("ast_raw_bytes",sum(len(s.encode()) for s in src)==p["ast_raw_bytes"])
for f,s in zip(fs,src[1:]): ck("hash "+f["name"],sha(norm(s))==f["hash"])
ck("order",i["order"]==[f["name"] for f in fs])
m=merkle(src[0],[(f["name"],f["hash"]) for f in fs])
ck("merkle_root idx+prov+uri",m==i["merkle_root"]==p["merkle_root"] and p["snapshot_uri"]=="karyon+rust://merkle/"+m)
ck("idx/prov format,language,module",all(i[k]==p[k] for k in("format","language","module")) and p["format"]=="2.1-rust")
print("merkle",m,"\nalloc ",p["alloc_sections_sha256"]); sys.exit(bool(bad))
E
python3 .work/unfold.py metrics_rs_bin score_item && echo ---- && python3 .work/verify.py metrics_rs_bin
```
```text
'fn score_item(x: i64) -> i64 {\n    x * 2\n}'
fn score_item(x: i64) -> i64 {
    x * 2
}
hash ok True
ast bytes read 51 of 327
preads [('ehdr', 64), ('shdrs', 2816), ('.shstrtab', 449), ('.karyon.idx', 1222), ('slice:score_item', 51)]
----
ok   sections unique, non-ALLOC, addr 0
ok   outside every PT_LOAD
ok   target_arch
ok   alloc_sections_sha256
ok   slices partition ast
ok   single zstd frames
ok   ast_raw_bytes
ok   hash clamp
ok   hash score_item
ok   hash sum_window
ok   hash main
ok   order
ok   merkle_root idx+prov+uri
ok   idx/prov format,language,module
merkle 9abf46eefe7eb6330d8c10c13e3ad9134ca9c052df1e642b1d992f6d60e22774 
alloc  1d95db9b0a05329ba21d7439087a36503b4b6e7a9849a964769a8e57d9f53166
```

### Step 4: `Patch, compile, repack, verify and run both binaries`
```bash
cd /tmp/karyon_speconly_demo
cat > .work/patch.py <<'E'
import subprocess; from k import *
W=".work/"; e=Elf("metrics_rs_bin"); p=json.loads(e.read(".karyon.prov")); i=json.loads(e.read(".karyon.idx"))
ps=i["preamble_slice"]; pre=unz(e.slice(ps["ast_offset"],ps["ast_zstd_len"],"pre"))
src={f["name"]:unz(e.slice(f["ast_offset"],f["ast_zstd_len"],"s")) for f in i["functions"]}
assert src["score_item"].count("x * 2")==1
src["score_item"]=src["score_item"].replace("x * 2","x * x")
rs="\n\n".join(([pre] if pre.strip() else [])+[src[n] for n in i["order"]])+"\n"
open(W+"metrics.rs","w").write(rs); print(rs)
rv=subprocess.check_output(["rustc","--version"],text=True).strip(); assert rv==p["rustc"],rv
cmd=["rustc",*p["opt_flags"],"--crate-name",p["module"],W+"metrics.rs","-o",W+"clean"]
print(" ".join(cmd)); subprocess.run(cmd,check=True)
c=lambda s:zstd.compress(s.encode(),level=12)
ast=c(pre); i["preamble_slice"]={"ast_offset":0,"ast_zstd_len":len(ast)}
for f in i["functions"]:
    z=c(src[f["name"]]); f.update(hash=sha(norm(src[f["name"]])),ast_offset=len(ast),ast_zstd_len=len(z)); ast+=z
m=merkle(pre,[(f["name"],f["hash"]) for f in i["functions"]]); i["merkle_root"]=m
p.update(merkle_root=m,alloc_sections_sha256=alloc_digest(Elf(W+"clean")),rustc=rv,
  target_arch=ARCH[Elf(W+"clean").machine],ast_raw_bytes=len(pre.encode())+sum(len(s.encode()) for s in src.values()),
  ast_zstd_bytes=len(ast),snapshot_uri="karyon+rust://merkle/"+m)
J=lambda o:json.dumps(o,separators=(",",":")).encode()
a=["objcopy"]
for n,b in((".karyon.idx",J(i)),(".karyon.ast",ast),(".karyon.prov",J(p))):
    open(W+n[1:],"wb").write(b); a+=["--add-section",f"{n}={W}{n[1:]}","--set-section-flags",n+"=contents,readonly"]
subprocess.run(a+[W+"clean","metrics_rs_v2"],check=True); os.chmod("metrics_rs_v2",0o755)
E
sha256sum metrics_rs_bin
python3 .work/patch.py && python3 .work/verify.py metrics_rs_v2 && python3 .work/unfold.py metrics_rs_v2 score_item
for b in metrics_rs_bin metrics_rs_v2; do echo "== $b"; ./$b; echo "exit $?"; done
echo; python3 - <<'E'
import sys; sys.path.insert(0,'.work'); from k import *
a,b=[json.loads(Elf(x).read(".karyon.idx")) for x in("metrics_rs_bin","metrics_rs_v2")]
print("changed:",[f["name"] for f,g in zip(a["functions"],b["functions"]) if f["hash"]!=g["hash"]])
E
sha256sum metrics_rs_bin; readelf -SW metrics_rs_v2 | grep karyon
```
```text
5f27748dd75d83016e82b0c0ee70c20aab1c83f3a3276af799bb094a11b36816  metrics_rs_bin
fn clamp(x: i64, lo: i64, hi: i64) -> i64 {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

fn score_item(x: i64) -> i64 {
    x * x
}

fn sum_window(n: i64) -> i64 {
    let mut total: i64 = 0;
    for i in 1..=n {
        total += score_item(clamp(i, 0, n));
    }
    total
}

fn main() {
    println!("{}", sum_window(10));
}

rustc -C opt-level=3 -C target-cpu=native --crate-name metrics .work/metrics.rs -o .work/clean
ok   sections unique, non-ALLOC, addr 0
ok   outside every PT_LOAD
ok   target_arch
ok   alloc_sections_sha256
ok   slices partition ast
ok   single zstd frames
ok   ast_raw_bytes
ok   hash clamp
ok   hash score_item
ok   hash sum_window
ok   hash main
ok   order
ok   merkle_root idx+prov+uri
ok   idx/prov format,language,module
merkle d57004d851d7985dada96186ebaec3c881b7e12cd194f9e238d3f05788d5ea85 
alloc  1b8cafd249b691cb149068b17baf1a38f2f62f7866010520f2052f85e7ccbd2f
'fn score_item(x: i64) -> i64 {\n    x * x\n}'
fn score_item(x: i64) -> i64 {
    x * x
}
hash ok True
ast bytes read 51 of 327
preads [('ehdr', 64), ('shdrs', 2816), ('.shstrtab', 449), ('.karyon.idx', 1222), ('slice:score_item', 51)]
== metrics_rs_bin
110
exit 0
== metrics_rs_v2
385
exit 0

changed: ['score_item']
5f27748dd75d83016e82b0c0ee70c20aab1c83f3a3276af799bb094a11b36816  metrics_rs_bin
  [38] .karyon.prov      PROGBITS        0000000000000000 40d466 000209 00      0   0  1
  [39] .karyon.ast       PROGBITS        0000000000000000 40d66f 000147 00      0   0  1
  [40] .karyon.idx       PROGBITS        0000000000000000 40d7b6 0004c6 00      0   0  1
```

### Step 5: `Remove my scratch directory`
```bash
rm -r .work && command ls -la
```
```text
total 8520
drwxrwxrwx   2 depmod depmod     100 Dec 27 22:52 .
drwxrwxrwt 601 root   root     13760 Dec 27 22:52 ..
-rw-r--r--   1 depmod depmod    7435 Dec 27 22:32 CONTAINER_SPEC.md
-rwxr-xr-x   1 depmod depmod 4355544 Dec 27 22:32 metrics_rs_bin
-rwxr-xr-x   1 depmod depmod 4355560 Dec 27 22:52 metrics_rs_v2
```

## Final Agent Summary

`metrics_rs_v2` is built and passes every check in the spec's verify step. It prints **385** (the sum of i² for 1 to 10), where the original prints **110** (the sum of 2i). Both exit 0.

**1. Inspect:** I read only the ELF header, section table, section names, `.karyon.prov` (521 B) and `.karyon.idx` (1,222 B). The binary is `2.1-rust`, module `metrics`, x86_64, with functions `clamp`, `score_item`, `sum_window` and `main`.

**2. Lazy unfold:** `score_item` was the only function unfolded, and its hash matched. That took **51 of 327** `.karyon.ast` bytes (15.6%) in one `pread`. Its body was `x * 2`.

**3. Patch and repack:** The body is now `x * x`, compiled with rustc 1.97.1 (the same version recorded in `.karyon.prov`) and `-C opt-level=3 -C target-cpu=native`. Only `score_item`'s hash changed.

**4. Verification:** I ran the same full check on both binaries, and both passed:

| | `metrics_rs_bin` | `metrics_rs_v2` |
|---|---|---|
| `alloc_sections_sha256` recomputed | `1d95db9b…` ok | `1b8cafd2…` ok |
| `merkle_root` recomputed (index, provenance and URI agree) | `9abf46ee…` ok | `d57004d8…` ok |
| 4 function hashes | ok | ok |
| Slices are contiguous single zstd frames | ok | ok |
| `.karyon.*` sections unique, non-ALLOC, outside `PT_LOAD` | ok | ok |

**CHANGES MADE:**
- `metrics_rs_v2`: new file. I deleted my scratch directory afterwards.

**THINGS I DIDN'T TOUCH:**
- `metrics_rs_bin`: its SHA-256 is the same before and after.
- Obsidian vault: I skipped the usual daily note because you limited access to this directory.

**POTENTIAL CONCERNS:**
- **Digest timing:** the full digest check can't happen during inspect. `alloc_sections_sha256` hashes `.text`, and `merkle_root` needs the preamble from `.karyon.ast`. I ran it as a separate step after the unfold and before patching; the spec should probably say this explicitly.
- **Overflow:** `x * x` overflows `i64` at much smaller inputs than `x * 2` (above about 3.04 billion), and `opt-level=3` wraps silently. That doesn't matter for the hardcoded `sum_window(10)`.
- **Portability:** `target-cpu=native` means `metrics_rs_v2` may not run on older CPUs.
