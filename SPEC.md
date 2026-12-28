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
