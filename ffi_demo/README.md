# Scaling Karyon: C-ABI FFI, Shared-Object (`.so`) Linking, and a Minimal HTTP/1.1 Demo

This minimal extension prototype illustrates how Karyon's LLVM backend and effect-boundary index can link against C shared objects (`.so`) for a simple TCP/HTTP responder.

## Architecture: `(extern ...)` + Thin C Shim + Effect Boundaries

Karyon lowers to LLVM IR using C-ABI calling conventions for `i64`, `double`, and pointer (`ptr`) arguments. Foreign functions whose signatures already use those types can be declared directly with `(extern ...)`; typical POSIX functions that return 32-bit `int` or take `struct sockaddr_in` require a thin C shim (`libkaryon_net.c` -> `libkaryon_net.so`), just as in this demo:

```karyon
(extern tcp_listen      ((port i64))                       i64 (net)       "krn_tcp_listen")
(extern tcp_read        ((fd i64) (buf buf_u8) (cap i64))  i64 (net write) "krn_tcp_read")
(extern buf_starts_with ((buf buf_u8) (n i64) (prefix cstr)) i64 ()        "krn_buf_starts_with")
```

This creates a **trust boundary**, not a proof: the foreign C implementation is trusted to obey its declared effect annotation (just like `extern "C"` in Rust is `unsafe`), while Karyon's static checker transitively prevents pure `()` functions such as `classify_route` and `response_for` from invoking `(net)` or `(write)` symbols.

## Explicit Prototype Limitations (`karyon_ffi.py`)

`karyon_ffi.py` is a minimal standalone FFI demonstrator, not a feature-complete port of `karyon.py`:
- **ABI subset:** Only `i64`, `f64`, `u8`, `bool`, `void`, `buf_u8`, `buf_f64`, and `cstr` are supported (no 32-bit `int` or C structs without a shim).
- **Minimal HTTP responder:** `http_server.krn` performs a single `read()` per connection, matches request-line prefixes (`GET / `, `GET /health `), and issues a single unchecked `write()` — it does not implement full HTTP/1.1 framing, keep-alive, or partial-read/write loops.
- **Tooling subset:** Exposes `build` and `inspect` only (no `verify`, `unfold`, `patch`, or `SHF_ALLOC` section digests). Contracts (`pre`/`post`) are typechecked as pure `()` expressions and stored in `.karyon.idx`, but runtime contract traps are not emitted by `karyon_ffi.py`, and function hashes hash canonical source text rather than alpha-normalized SCCs.

## What the LLM Sees (`inspect`)

`python3 karyon_ffi.py inspect http_server_bin` seeks directly to `.karyon.idx` without decompressing the 802-byte `.karyon.ast` section:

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

## Build & Verify

```bash
clang -O3 -shared -fPIC libkaryon_net.c -o libkaryon_net.so
python3 karyon_ffi.py build http_server.krn -L . -l karyon_net -o http_server_bin
python3 karyon_ffi.py inspect http_server_bin
ldd http_server_bin
./http_server_bin   # listens on 127.0.0.1:18099 and serves 3 HTTP requests
```
