#!/usr/bin/env python3
"""
kfc.py — Karyon Systems Compiler (Format 2.1-sys) for larger native programs like `kfoot`.

Extends Karyon's canonical S-expression systems language with:
  - `buf_i64` (typed 64-bit integer buffers: `new_i64`, `get`, `put`, `free`)
  - `cstr` (UTF-8 NUL-terminated string literals)
  - C-ABI `(extern <name> ((<p> <ty>)...) <ret> (<effects>...) "<c_sym>")`
  - `(sys)` effect boundary separating OS/Wayland/PTY syscalls from pure/render functions
  - Bitwise `i64` operators: `band`, `bor`, `bxor`, `shl`, `shr` (logical), `ashr`, `bnot`
  - Full Format-2.1 Self-Carrying Chromatin ELF64 container (`build`, `inspect`, `unfold`,
    `view`, `verify`, `patch`), storing `link_flags` in `.karyon.prov` so offline
    binary-to-binary `patch` rebuilds dynamically linked executables with zero extra flags.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import struct
import subprocess
import sys
import tempfile
import time
from compression import zstd
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Reuse verified unbuffered ELF64 os.pread reader, SHF_ALLOC digest, and single-frame zstd helper.
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE.parent, _HERE.parent / "ai-native-pl"):
    if (_cand / "karyon.py").exists():
        sys.path.insert(0, str(_cand))
        break
import karyon as kbase

FORMAT_VERSION = "2.2-sys"
KIDX_MAGIC = b"KIDX"
KIDX_VERSION = 2
KIDX_FLAG_ZSTD = 0x01

TYPE_LIST = ["i64", "f64", "u8", "bool", "void", "buf_u8", "buf_i64", "buf_f64", "cstr"]
TYPE_TO_TAG = {t: i for i, t in enumerate(TYPE_LIST)}
EFF_BITS = {"alloc": 1, "write": 2, "io": 4, "sys": 8}

VALUE_TYPES = {"i64", "f64", "u8", "bool", "buf_u8", "buf_i64", "buf_f64", "cstr"}
VALID_TYPES = VALUE_TYPES | {"void"}
VALID_EFFECTS = {"alloc", "write", "io", "sys"}

LLVM_TY = {
    "i64": "i64",
    "f64": "double",
    "u8": "i8",
    "bool": "i1",
    "void": "void",
    "buf_u8": "ptr",
    "buf_i64": "ptr",
    "buf_f64": "ptr",
    "cstr": "ptr",
}

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
KEYWORDS = {
    "mod", "fn", "extern", "pre", "post", "let", "mut", "set",
    "if", "while", "for", "do", "ret", "true", "false", "res",
    "new_u8", "new_i64", "new_f64", "free", "get", "put",
    "print_i64", "print_f64", "i2f", "f2i", "i2u8", "u82i", "neg",
    "band", "bor", "bxor", "shl", "shr", "ashr", "bnot",
} | VALID_TYPES


class KfcError(Exception):
    def __init__(self, code: str, message: str, fn: str = "", node: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.fn = fn
        self.node = node

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.fn:
            d["fn"] = self.fn
        if self.node:
            d["node"] = self.node
        return d


@dataclass(frozen=True)
class Sym:
    name: str


@dataclass(frozen=True)
class StrLit:
    value: str


@dataclass
class ExternDecl:
    name: str
    params: list[tuple[str, str]]
    ret: str
    effects: list[str]
    c_sym: str
    canonical: str = ""


@dataclass
class FnDecl:
    name: str
    params: list[tuple[str, str]]
    ret: str
    effects: list[str]
    pre: list[Any]
    post: list[Any]
    body: list[Any]
    canonical: str = ""
    hash_hex: str = ""
    calls_fns: list[str] = field(default_factory=list)
    calls_externs: list[str] = field(default_factory=list)


@dataclass
class Module:
    name: str
    externs: list[ExternDecl]
    functions: list[FnDecl]
    merkle_root: str = ""


# ---------------------------------------------------------------------------
# Lexer & Parser
# ---------------------------------------------------------------------------

def tokenize(src: str) -> list[tuple[str, Any]]:
    toks: list[tuple[str, Any]] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
        elif c == ";":
            while i < n and src[i] != "\n":
                i += 1
        elif c in "()":
            toks.append((c, c))
            i += 1
        elif c == '"':
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                elif src[j] == '"':
                    break
                else:
                    j += 1
            if j >= n:
                raise KfcError("E_SYNTAX", "Unterminated string literal")
            raw = src[i : j + 1]
            try:
                val = json.loads(raw)
                val.encode("utf-8")
            except Exception as exc:
                raise KfcError("E_SYNTAX", f"Invalid string literal {raw}: {exc}") from exc
            toks.append(("STR", val))
            i = j + 1
        else:
            j = i
            while j < n and not src[j].isspace() and src[j] not in '();"':
                j += 1
            w = src[i:j]
            if re.fullmatch(r"-?0x[0-9a-fA-F]+", w):
                iv = int(w, 16)
                if iv < -(1 << 63) or iv > (1 << 63) - 1:
                    raise KfcError("E_SYNTAX", f"Hex i64 literal out of range: {w}")
                toks.append(("INT", iv))
            elif re.fullmatch(r"-?\d+", w):
                iv = int(w)
                if iv < -(1 << 63) or iv > (1 << 63) - 1:
                    raise KfcError("E_SYNTAX", f"i64 literal out of range: {w}")
                toks.append(("INT", iv))
            elif re.fullmatch(r"-?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|-?\d+[eE][+-]?\d+", w):
                fv = float(w)
                if not math.isfinite(fv):
                    raise KfcError("E_SYNTAX", f"Non-finite f64 literal: {w}")
                toks.append(("FLT", fv))
            elif w == "true":
                toks.append(("BOOL", True))
            elif w == "false":
                toks.append(("BOOL", False))
            else:
                toks.append(("SYM", w))
            i = j
    return toks


def parse_sexprs(src: str) -> list[Any]:
    toks = tokenize(src)
    pos = 0

    def rd() -> Any:
        nonlocal pos
        if pos >= len(toks):
            raise KfcError("E_SYNTAX", "Unexpected EOF")
        k, v = toks[pos]
        pos += 1
        if k == "(":
            lst = []
            while pos < len(toks) and toks[pos][0] != ")":
                lst.append(rd())
            if pos >= len(toks):
                raise KfcError("E_SYNTAX", "Missing closing ')'")
            pos += 1
            return lst
        if k == ")":
            raise KfcError("E_SYNTAX", "Unexpected ')'")
        if k == "SYM":
            return Sym(v)
        if k == "STR":
            return StrLit(v)
        return v

    out = []
    while pos < len(toks):
        out.append(rd())
    return out


def format_sexpr(node: Any) -> str:
    if isinstance(node, Sym):
        return node.name
    if isinstance(node, StrLit):
        return json.dumps(node.value)
    if isinstance(node, bool):
        return "true" if node else "false"
    if isinstance(node, int):
        return str(node)
    if isinstance(node, float):
        if node == 0.0:
            return "-0.0" if math.copysign(1.0, node) < 0 else "0.0"
        s = repr(node)
        if "." not in s and "e" not in s and "E" not in s:
            s += ".0"
        return s
    if isinstance(node, list):
        return "(" + " ".join(format_sexpr(x) for x in node) + ")"
    raise KfcError("E_INTERNAL", f"Cannot format {node!r}")


def _check_ident(sym: Any, ctx: str) -> str:
    if not isinstance(sym, Sym) or not IDENT_RE.match(sym.name) or sym.name in KEYWORDS:
        raise KfcError("E_SYNTAX", f"Invalid identifier in {ctx}: {sym!r}")
    return sym.name


def parse_fn_node(item: Any) -> FnDecl:
    if not isinstance(item, list) or len(item) < 6 or item[0] != Sym("fn"):
        raise KfcError("E_SYNTAX", f"Expected (fn ...), got {format_sexpr(item)[:80]}")
    name = _check_ident(item[1], "fn name")
    if not isinstance(item[2], list):
        raise KfcError("E_SYNTAX", "Expected parameter list", fn=name)
    params: list[tuple[str, str]] = []
    seen_p: set[str] = set()
    for p in item[2]:
        if not isinstance(p, list) or len(p) != 2:
            raise KfcError("E_SYNTAX", f"Bad param {p!r}", fn=name)
        pn = _check_ident(p[0], "param")
        if pn in seen_p:
            raise KfcError("E_SYNTAX", f"Duplicate param {pn}", fn=name)
        seen_p.add(pn)
        if not isinstance(p[1], Sym) or p[1].name not in VALUE_TYPES:
            raise KfcError("E_TYPE", f"Invalid param type {p[1]!r}", fn=name)
        params.append((pn, p[1].name))
    if not isinstance(item[3], Sym) or item[3].name not in VALID_TYPES:
        raise KfcError("E_TYPE", f"Invalid return type {item[3]!r}", fn=name)
    ret = item[3].name
    if not isinstance(item[4], list):
        raise KfcError("E_SYNTAX", "Expected effect list", fn=name)
    effs: list[str] = []
    for e in item[4]:
        if not isinstance(e, Sym) or e.name not in VALID_EFFECTS:
            raise KfcError("E_EFFECT", f"Unknown effect {e!r}", fn=name)
        effs.append(e.name)
    effs = sorted(set(effs))

    pre: list[Any] = []
    post: list[Any] = []
    body: list[Any] = []
    in_contracts = True
    for expr in item[5:]:
        if in_contracts and isinstance(expr, list) and len(expr) == 2 and expr[0] == Sym("pre"):
            pre.append(expr[1])
        elif in_contracts and isinstance(expr, list) and len(expr) == 2 and expr[0] == Sym("post"):
            post.append(expr[1])
        else:
            in_contracts = False
            body.append(expr)
    if not body:
        raise KfcError("E_SYNTAX", "Function body cannot be empty", fn=name)

    canon_node = [
        Sym("fn"), Sym(name),
        [[Sym(pn), Sym(pt)] for pn, pt in params],
        Sym(ret),
        [Sym(e) for e in effs],
        *[[Sym("pre"), c] for c in pre],
        *[[Sym("post"), c] for c in post],
        *body,
    ]
    return FnDecl(name, params, ret, effs, pre, post, body, canonical=format_sexpr(canon_node))


def parse_extern_node(item: Any) -> ExternDecl:
    if not isinstance(item, list) or len(item) != 6 or item[0] != Sym("extern"):
        raise KfcError("E_SYNTAX", f"Expected (extern name ((p ty)...) ret (effs...) \"csym\")")
    name = _check_ident(item[1], "extern name")
    if not isinstance(item[2], list):
        raise KfcError("E_SYNTAX", "Expected extern param list", fn=name)
    params: list[tuple[str, str]] = []
    for p in item[2]:
        if not isinstance(p, list) or len(p) != 2:
            raise KfcError("E_SYNTAX", f"Bad extern param {p!r}", fn=name)
        pn = _check_ident(p[0], "extern param")
        if not isinstance(p[1], Sym) or p[1].name not in VALUE_TYPES:
            raise KfcError("E_TYPE", f"Invalid extern param type {p[1]!r}", fn=name)
        params.append((pn, p[1].name))
    if not isinstance(item[3], Sym) or item[3].name not in VALID_TYPES:
        raise KfcError("E_TYPE", f"Invalid extern return type {item[3]!r}", fn=name)
    ret = item[3].name
    if not isinstance(item[4], list):
        raise KfcError("E_SYNTAX", "Expected extern effect list", fn=name)
    effs = sorted({e.name for e in item[4] if isinstance(e, Sym) and e.name in VALID_EFFECTS})
    if len(effs) != len(set(e.name if isinstance(e, Sym) else "" for e in item[4])):
        raise KfcError("E_EFFECT", f"Invalid extern effects in {name}", fn=name)
    if not isinstance(item[5], StrLit) or not IDENT_RE.match(item[5].value):
        raise KfcError("E_SYNTAX", f"Invalid C symbol name in extern {name}: {item[5]!r}", fn=name)
    canon_node = [
        Sym("extern"), Sym(name),
        [[Sym(pn), Sym(pt)] for pn, pt in params],
        Sym(ret), [Sym(e) for e in effs], StrLit(item[5].value),
    ]
    return ExternDecl(name, params, ret, effs, item[5].value, canonical=format_sexpr(canon_node))


def parse_module(src: str) -> Module:
    top = parse_sexprs(src)
    if len(top) != 1 or not isinstance(top[0], list) or len(top[0]) < 3 or top[0][0] != Sym("mod"):
        raise KfcError("E_SYNTAX", "Expected single top-level (mod <name> <decl>...)")
    mname = _check_ident(top[0][1], "module name")
    externs: list[ExternDecl] = []
    fns: list[FnDecl] = []
    seen: set[str] = set()
    for item in top[0][2:]:
        if isinstance(item, list) and item and item[0] == Sym("extern"):
            ex = parse_extern_node(item)
            if ex.name in seen:
                raise KfcError("E_SYNTAX", f"Duplicate symbol {ex.name}")
            seen.add(ex.name)
            externs.append(ex)
        elif isinstance(item, list) and item and item[0] == Sym("fn"):
            fn = parse_fn_node(item)
            if fn.name in seen:
                raise KfcError("E_SYNTAX", f"Duplicate symbol {fn.name}")
            seen.add(fn.name)
            fns.append(fn)
        else:
            raise KfcError("E_SYNTAX", f"Unexpected top-level item: {format_sexpr(item)[:60]}")
    if not fns:
        raise KfcError("E_SYNTAX", "Module must define at least one function")
    return Module(mname, externs, fns)


# ---------------------------------------------------------------------------
# Static Type & Effect Checker
# ---------------------------------------------------------------------------

def check_module(mod: Module) -> None:
    sigs: dict[str, tuple[list[str], str, set[str]]] = {}
    for ex in mod.externs:
        sigs[ex.name] = ([pt for _, pt in ex.params], ex.ret, set(ex.effects))
    for fn in mod.functions:
        sigs[fn.name] = ([pt for _, pt in fn.params], fn.ret, set(fn.effects))
    if "main" not in sigs:
        raise KfcError("E_ENTRY", "Module must define (fn main () i64 ...)")
    mp, mr, _ = sigs["main"]
    if mp or mr not in ("i64", "void"):
        raise KfcError("E_ENTRY", "main must have signature () -> i64 or void")

    for fn in mod.functions:
        declared = set(fn.effects)

        def req_eff(eff: str, node: Any) -> None:
            if eff not in declared:
                raise KfcError("E_EFFECT", f"Operation requires effect '{eff}' not declared in {fn.name}", fn=fn.name, node=format_sexpr(node)[:80])

        def check_expr(node: Any, env: dict[str, tuple[str, bool]], allow_impure: bool = True) -> str:
            if isinstance(node, bool):
                return "bool"
            if isinstance(node, int):
                return "i64"
            if isinstance(node, float):
                return "f64"
            if isinstance(node, StrLit):
                return "cstr"
            if isinstance(node, Sym):
                if node.name not in env:
                    raise KfcError("E_UNDEF", f"Undefined identifier '{node.name}'", fn=fn.name, node=node.name)
                return env[node.name][0]
            if not isinstance(node, list) or not node or not isinstance(node[0], Sym):
                raise KfcError("E_SYNTAX", f"Invalid expression {format_sexpr(node)[:80]}", fn=fn.name)
            op = node[0].name
            args = node[1:]

            if not allow_impure and op in ("let", "mut", "set", "while", "for", "do", "ret"):
                raise KfcError("E_CONTRACT", f"'{op}' not allowed inside pure contract", fn=fn.name, node=format_sexpr(node)[:80])

            if op in ("let", "mut"):
                if len(args) not in (2, 3):
                    raise KfcError("E_ARITY", f"{op} expects 2 or 3 args", fn=fn.name)
                vn = _check_ident(args[0], op)
                if len(args) == 3:
                    if not isinstance(args[1], Sym) or args[1].name not in VALUE_TYPES:
                        raise KfcError("E_TYPE", f"Invalid type annotation in {op}", fn=fn.name)
                    ann = args[1].name
                    et = check_expr(args[2], env, allow_impure)
                    if et != ann:
                        raise KfcError("E_TYPE", f"{op} {vn} expected {ann}, got {et}", fn=fn.name, node=format_sexpr(node)[:80])
                else:
                    et = check_expr(args[1], env, allow_impure)
                    if et not in VALUE_TYPES:
                        raise KfcError("E_TYPE", f"{op} {vn} cannot bind type {et}", fn=fn.name, node=format_sexpr(node)[:80])
                env[vn] = (et, op == "mut")
                return "void"

            if op == "set":
                if len(args) != 2 or not isinstance(args[0], Sym):
                    raise KfcError("E_SYNTAX", "set expects (set <var> <expr>)", fn=fn.name)
                vn = args[0].name
                if vn not in env:
                    raise KfcError("E_UNDEF", f"Undefined var '{vn}' in set", fn=fn.name)
                vt, is_mut = env[vn]
                if not is_mut:
                    raise KfcError("E_IMMUT", f"Cannot mutate immutable binding '{vn}'", fn=fn.name)
                et = check_expr(args[1], env, allow_impure)
                if et != vt:
                    raise KfcError("E_TYPE", f"set {vn} expected {vt}, got {et}", fn=fn.name, node=format_sexpr(node)[:80])
                return "void"

            if op == "do":
                if not args:
                    raise KfcError("E_SYNTAX", "Empty do block", fn=fn.name)
                sub = dict(env)
                t = "void"
                for e in args:
                    t = check_expr(e, sub, allow_impure)
                return t

            if op == "if":
                if len(args) not in (2, 3):
                    raise KfcError("E_ARITY", "if expects 2 or 3 args", fn=fn.name)
                ct = check_expr(args[0], env, allow_impure)
                if ct != "bool":
                    raise KfcError("E_TYPE", f"if condition must be bool, got {ct}", fn=fn.name)
                t1 = check_expr(args[1], dict(env), allow_impure)
                if len(args) == 2:
                    return "void"
                t2 = check_expr(args[2], dict(env), allow_impure)
                if t1 == "never":
                    return t2
                if t2 == "never":
                    return t1
                if t1 == t2:
                    return t1
                return "void"

            if op == "while":
                if len(args) < 2:
                    raise KfcError("E_ARITY", "while expects cond + body", fn=fn.name)
                ct = check_expr(args[0], env, allow_impure)
                if ct != "bool":
                    raise KfcError("E_TYPE", f"while cond must be bool, got {ct}", fn=fn.name)
                sub = dict(env)
                for e in args[1:]:
                    check_expr(e, sub, allow_impure)
                return "void"

            if op == "for":
                if len(args) < 2 or not isinstance(args[0], list) or len(args[0]) not in (3, 4):
                    raise KfcError("E_SYNTAX", "for expects (for (i start end [step]) body...)", fn=fn.name)
                hdr = args[0]
                vn = _check_ident(hdr[0], "for var")
                if check_expr(hdr[1], env, allow_impure) != "i64" or check_expr(hdr[2], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", "for start/end must be i64", fn=fn.name)
                if len(hdr) == 4 and check_expr(hdr[3], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", "for step must be i64", fn=fn.name)
                sub = dict(env)
                sub[vn] = ("i64", False)
                for e in args[1:]:
                    check_expr(e, sub, allow_impure)
                return "void"

            if op == "ret":
                if fn.ret == "void":
                    if args:
                        raise KfcError("E_TYPE", "void fn ret takes no value", fn=fn.name)
                    return "never"
                if len(args) != 1:
                    raise KfcError("E_ARITY", "non-void fn ret expects 1 value", fn=fn.name)
                et = check_expr(args[0], env, allow_impure)
                if et != fn.ret:
                    raise KfcError("E_TYPE", f"ret expected {fn.ret}, got {et}", fn=fn.name)
                return "never"

            if op in ("+", "-", "*", "/"):
                if len(args) != 2:
                    raise KfcError("E_ARITY", f"{op} expects 2 args", fn=fn.name)
                t1, t2 = check_expr(args[0], env, allow_impure), check_expr(args[1], env, allow_impure)
                if t1 != t2 or t1 not in ("i64", "f64"):
                    raise KfcError("E_TYPE", f"{op} requires matching i64|f64, got {t1}, {t2}", fn=fn.name, node=format_sexpr(node)[:80])
                return t1

            if op in ("%", "band", "bor", "bxor", "shl", "shr", "ashr"):
                if len(args) != 2:
                    raise KfcError("E_ARITY", f"{op} expects 2 args", fn=fn.name)
                t1, t2 = check_expr(args[0], env, allow_impure), check_expr(args[1], env, allow_impure)
                if t1 != "i64" or t2 != "i64":
                    raise KfcError("E_TYPE", f"{op} requires i64, got {t1}, {t2}", fn=fn.name, node=format_sexpr(node)[:80])
                return "i64"

            if op == "bnot":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", "bnot requires 1 i64", fn=fn.name)
                return "i64"

            if op == "neg":
                if len(args) != 1:
                    raise KfcError("E_ARITY", "neg expects 1 arg", fn=fn.name)
                t1 = check_expr(args[0], env, allow_impure)
                if t1 not in ("i64", "f64"):
                    raise KfcError("E_TYPE", f"neg requires i64|f64, got {t1}", fn=fn.name)
                return t1

            if op in ("<", "<=", ">", ">="):
                if len(args) != 2:
                    raise KfcError("E_ARITY", f"{op} expects 2 args", fn=fn.name)
                t1, t2 = check_expr(args[0], env, allow_impure), check_expr(args[1], env, allow_impure)
                if t1 != t2 or t1 not in ("i64", "f64", "u8"):
                    raise KfcError("E_TYPE", f"{op} requires matching i64|f64|u8, got {t1}, {t2}", fn=fn.name)
                return "bool"

            if op in ("==", "!="):
                if len(args) != 2:
                    raise KfcError("E_ARITY", f"{op} expects 2 args", fn=fn.name)
                t1, t2 = check_expr(args[0], env, allow_impure), check_expr(args[1], env, allow_impure)
                if t1 != t2 or t1 not in ("i64", "f64", "u8", "bool"):
                    raise KfcError("E_TYPE", f"{op} requires matching i64|f64|u8|bool, got {t1}, {t2}", fn=fn.name)
                return "bool"

            if op in ("&&", "||"):
                if len(args) != 2:
                    raise KfcError("E_ARITY", f"{op} expects 2 args", fn=fn.name)
                if check_expr(args[0], env, allow_impure) != "bool" or check_expr(args[1], env, allow_impure) != "bool":
                    raise KfcError("E_TYPE", f"{op} requires bool operands", fn=fn.name)
                return "bool"

            if op == "!":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "bool":
                    raise KfcError("E_TYPE", "! requires 1 bool", fn=fn.name)
                return "bool"

            if op == "i2f":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", "i2f requires i64", fn=fn.name)
                return "f64"
            if op == "f2i":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "f64":
                    raise KfcError("E_TYPE", "f2i requires f64", fn=fn.name)
                return "i64"
            if op == "i2u8":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", "i2u8 requires i64", fn=fn.name)
                return "u8"
            if op == "u82i":
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "u8":
                    raise KfcError("E_TYPE", "u82i requires u8", fn=fn.name)
                return "i64"

            if op in ("new_u8", "new_i64", "new_f64"):
                if not allow_impure:
                    raise KfcError("E_CONTRACT", f"{op} not allowed in pure contract", fn=fn.name)
                req_eff("alloc", node)
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != "i64":
                    raise KfcError("E_TYPE", f"{op} expects 1 i64 length", fn=fn.name)
                return {"new_u8": "buf_u8", "new_i64": "buf_i64", "new_f64": "buf_f64"}[op]

            if op == "free":
                if not allow_impure:
                    raise KfcError("E_CONTRACT", "free not allowed in pure contract", fn=fn.name)
                req_eff("alloc", node)
                if len(args) != 1 or check_expr(args[0], env, allow_impure) not in ("buf_u8", "buf_i64", "buf_f64"):
                    raise KfcError("E_TYPE", "free expects a buffer", fn=fn.name)
                return "void"

            if op == "get":
                if len(args) != 2:
                    raise KfcError("E_ARITY", "get expects (get buf idx)", fn=fn.name)
                bt = check_expr(args[0], env, allow_impure)
                it = check_expr(args[1], env, allow_impure)
                if it != "i64" or bt not in ("buf_u8", "buf_i64", "buf_f64"):
                    raise KfcError("E_TYPE", f"get expects (buf, i64), got ({bt}, {it})", fn=fn.name, node=format_sexpr(node)[:80])
                return {"buf_u8": "u8", "buf_i64": "i64", "buf_f64": "f64"}[bt]

            if op == "put":
                if not allow_impure:
                    raise KfcError("E_CONTRACT", "put not allowed in pure contract", fn=fn.name)
                req_eff("write", node)
                if len(args) != 3:
                    raise KfcError("E_ARITY", "put expects (put buf idx val)", fn=fn.name)
                bt = check_expr(args[0], env, allow_impure)
                it = check_expr(args[1], env, allow_impure)
                vt = check_expr(args[2], env, allow_impure)
                expected_v = {"buf_u8": "u8", "buf_i64": "i64", "buf_f64": "f64"}.get(bt)
                if it != "i64" or expected_v is None or vt != expected_v:
                    raise KfcError("E_TYPE", f"put expects ({bt}, i64, {expected_v}), got ({bt}, {it}, {vt})", fn=fn.name, node=format_sexpr(node)[:80])
                return "void"

            if op in ("print_i64", "print_f64"):
                if not allow_impure:
                    raise KfcError("E_CONTRACT", f"{op} not allowed in pure contract", fn=fn.name)
                req_eff("io", node)
                want = "i64" if op == "print_i64" else "f64"
                if len(args) != 1 or check_expr(args[0], env, allow_impure) != want:
                    raise KfcError("E_TYPE", f"{op} expects 1 {want}", fn=fn.name)
                return "void"

            if op in sigs:
                ptypes, rtype, ceffs = sigs[op]
                if not allow_impure and ceffs:
                    raise KfcError("E_CONTRACT", f"Effectful call '{op}' not allowed in pure contract", fn=fn.name)
                for eff in sorted(ceffs):
                    req_eff(eff, node)
                if len(args) != len(ptypes):
                    raise KfcError("E_ARITY", f"{op} expects {len(ptypes)} args, got {len(args)}", fn=fn.name)
                for i_a, (a, pt) in enumerate(zip(args, ptypes)):
                    at = check_expr(a, env, allow_impure)
                    if at != pt:
                        raise KfcError("E_TYPE", f"{op} arg {i_a} expected {pt}, got {at}", fn=fn.name, node=format_sexpr(node)[:80])
                return rtype

            raise KfcError("E_UNDEF", f"Unknown function or operator '{op}'", fn=fn.name, node=format_sexpr(node)[:80])

        entry_env: dict[str, tuple[str, bool]] = {pn: (pt, False) for pn, pt in fn.params}
        for c in fn.pre:
            if check_expr(c, dict(entry_env), allow_impure=False) != "bool":
                raise KfcError("E_CONTRACT", "pre condition must be bool", fn=fn.name)
        post_env = dict(entry_env)
        if fn.ret != "void":
            post_env["res"] = (fn.ret, False)
        for c in fn.post:
            if check_expr(c, dict(post_env), allow_impure=False) != "bool":
                raise KfcError("E_CONTRACT", "post condition must be bool", fn=fn.name)

        body_env = dict(entry_env)
        last_t = "void"
        for e in fn.body:
            last_t = check_expr(e, body_env, allow_impure=True)
        if fn.ret != "void" and last_t not in (fn.ret, "never"):
            raise KfcError("E_TYPE", f"Function {fn.name} must return {fn.ret}, body ended with {last_t}", fn=fn.name)


# ---------------------------------------------------------------------------
# Alpha-Normalized 256-Bit Content Hashing (Tarjan SCC)
# ---------------------------------------------------------------------------

def _alpha_norm(node: Any, scopes: list[dict[str, str]], next_slot: list[int], callee_map: dict[str, str]) -> Any:
    def lookup(name: str) -> str | None:
        for sc in reversed(scopes):
            if name in sc:
                return sc[name]
        return None

    if isinstance(node, Sym):
        hit = lookup(node.name)
        if hit is not None:
            return Sym(hit)
        if node.name in callee_map:
            return Sym("#" + callee_map[node.name])
        return node
    if not isinstance(node, list) or not node:
        return node
    head = node[0]
    if not isinstance(head, Sym):
        return [_alpha_norm(x, scopes, next_slot, callee_map) for x in node]
    op = head.name
    if op in ("let", "mut"):
        vn = node[1].name
        val_norm = _alpha_norm(node[-1], scopes, next_slot, callee_map)
        slot = f"${next_slot[0]}"
        next_slot[0] += 1
        scopes[-1][vn] = slot
        return [head, Sym(slot), *node[2:-1], val_norm]
    if op == "for":
        hdr = node[1]
        vn = hdr[0].name
        h_rest = [_alpha_norm(x, scopes, next_slot, callee_map) for x in hdr[1:]]
        scopes.append({})
        slot = f"${next_slot[0]}"
        next_slot[0] += 1
        scopes[-1][vn] = slot
        body = [_alpha_norm(e, scopes, next_slot, callee_map) for e in node[2:]]
        scopes.pop()
        return [head, [Sym(slot), *h_rest], *body]
    if op in ("do", "while"):
        if op == "while":
            cond = _alpha_norm(node[1], scopes, next_slot, callee_map)
            scopes.append({})
            body = [_alpha_norm(e, scopes, next_slot, callee_map) for e in node[2:]]
            scopes.pop()
            return [head, cond, *body]
        scopes.append({})
        body = [_alpha_norm(e, scopes, next_slot, callee_map) for e in node[1:]]
        scopes.pop()
        return [head, *body]
    if op == "if":
        cond = _alpha_norm(node[1], scopes, next_slot, callee_map)
        scopes.append({})
        th = _alpha_norm(node[2], scopes, next_slot, callee_map)
        scopes.pop()
        if len(node) == 4:
            scopes.append({})
            el = _alpha_norm(node[3], scopes, next_slot, callee_map)
            scopes.pop()
            return [head, cond, th, el]
        return [head, cond, th]
    if op in callee_map and lookup(op) is None:
        return [Sym("#" + callee_map[op]), *[_alpha_norm(x, scopes, next_slot, callee_map) for x in node[1:]]]
    return [head, *[_alpha_norm(x, scopes, next_slot, callee_map) for x in node[1:]]]


def _collect_calls(node: Any, locals_set: set[str], fn_names: set[str], out: set[str]) -> None:
    if not isinstance(node, list) or not node:
        return
    head = node[0]
    if isinstance(head, Sym):
        op = head.name
        if op in ("let", "mut"):
            _collect_calls(node[-1], locals_set, fn_names, out)
            locals_set.add(node[1].name)
            return
        if op == "for":
            for x in node[1][1:]:
                _collect_calls(x, locals_set, fn_names, out)
            sub = set(locals_set) | {node[1][0].name}
            for e in node[2:]:
                _collect_calls(e, sub, fn_names, out)
            return
        if op in ("do", "while", "if"):
            for e in node[1:]:
                _collect_calls(e, set(locals_set), fn_names, out)
            return
        if op in fn_names and op not in locals_set:
            out.add(op)
    for x in node[1:]:
        _collect_calls(x, locals_set, fn_names, out)


def hash_module(mod: Module) -> None:
    fn_map = {f.name: f for f in mod.functions}
    fn_names = set(fn_map)
    ext_names = {ex.name for ex in mod.externs}
    all_callables = fn_names | ext_names
    ext_hashes = {ex.name: hashlib.sha256(ex.canonical.encode("utf-8")).hexdigest() for ex in mod.externs}

    adj: dict[str, set[str]] = {}
    for f in mod.functions:
        calls: set[str] = set()
        locs = {p for p, _ in f.params}
        for c in f.pre + f.post:
            _collect_calls(c, set(locs), all_callables, calls)
        for e in f.body:
            _collect_calls(e, locs, all_callables, calls)
        f.calls_fns = sorted(calls & fn_names)
        f.calls_externs = sorted(calls & ext_names)
        adj[f.name] = calls & fn_names

    # Tarjan SCC (outputs SCCs in reverse topological order: callees first)
    index = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index
        indices[v] = low[v] = index
        index += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(adj[v]):
            if w not in indices:
                strongconnect(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(comp)

    for v in sorted(fn_names):
        if v not in indices:
            strongconnect(v)

    resolved: dict[str, str] = dict(ext_hashes)

    def norm_fn(f: FnDecl, cmap: dict[str, str]) -> str:
        scopes: list[dict[str, str]] = [{}]
        nxt = [0]
        p_norm = []
        for pn, pt in f.params:
            sl = f"${nxt[0]}"
            nxt[0] += 1
            scopes[0][pn] = sl
            p_norm.append([Sym(sl), Sym(pt)])
        pre_n = [_alpha_norm(c, [dict(scopes[0])], list(nxt), cmap) for c in f.pre]
        post_sc = [dict(scopes[0])]
        post_n = [_alpha_norm(c, post_sc, list(nxt), cmap) for c in f.post]
        body_n = [_alpha_norm(e, scopes, nxt, cmap) for e in f.body]
        return format_sexpr([
            Sym("fn"), p_norm, Sym(f.ret), [Sym(e) for e in f.effects],
            *[[Sym("pre"), c] for c in pre_n],
            *[[Sym("post"), c] for c in post_n],
            *body_n,
        ])

    for comp in sccs:
        if len(comp) == 1 and comp[0] not in adj[comp[0]]:
            name = comp[0]
            h = hashlib.sha256(norm_fn(fn_map[name], resolved).encode("utf-8")).hexdigest()
            resolved[name] = h
            fn_map[name].hash_hex = h
        else:
            pre_map = {**resolved, **{m: "self" for m in comp}}
            ordered = sorted(comp, key=lambda m: (hashlib.sha256(norm_fn(fn_map[m], pre_map).encode("utf-8")).hexdigest(), m))
            scc_map = {**resolved, **{m: f"scc{i}" for i, m in enumerate(ordered)}}
            cyc_body = "\n".join(norm_fn(fn_map[m], scc_map) for m in ordered)
            cyc_hash = hashlib.sha256(cyc_body.encode("utf-8")).hexdigest()
            for i, m in enumerate(ordered):
                h = hashlib.sha256(f"{cyc_hash}:{i}".encode("utf-8")).hexdigest()
                resolved[m] = h
                fn_map[m].hash_hex = h

    merkle_lines = [f"extern:{ex.name}:{ext_hashes[ex.name]}" for ex in sorted(mod.externs, key=lambda x: x.name)]
    merkle_lines += [f"{f.name}:{f.hash_hex}" for f in sorted(mod.functions, key=lambda x: x.name)]
    mod.merkle_root = hashlib.sha256("\n".join(merkle_lines).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# LLVM IR Code Generator (Two-Tier: fast / release)
# ---------------------------------------------------------------------------

def _llvm_f64_lit(v: float) -> str:
    bits = struct.unpack("<Q", struct.pack("<d", v))[0]
    return f"0x{bits:016X}"


def _c_escape(s: str) -> tuple[str, int]:
    b = s.encode("utf-8") + b"\x00"
    out = "".join(chr(x) if 32 <= x < 127 and chr(x) not in '"\\' else f"\\{x:02X}" for x in b)
    return out, len(b)


def emit_llvm_ir(mod: Module, tier: str = "release") -> str:
    strings: dict[str, tuple[str, int]] = {}

    def intern_str(s: str) -> tuple[str, int]:
        if s not in strings:
            esc, ln = _c_escape(s)
            strings[s] = (f"@.str.{len(strings)}", ln)
        return strings[s]

    sigs: dict[str, tuple[list[str], str, str]] = {}
    for ex in mod.externs:
        sigs[ex.name] = ([pt for _, pt in ex.params], ex.ret, "@" + ex.c_sym)
    for fn in mod.functions:
        sigs[fn.name] = ([pt for _, pt in fn.params], fn.ret, "@krn_" + fn.name)

    decls = [
        "declare ptr @calloc(i64, i64)",
        "declare void @free(ptr)",
        "declare i32 @printf(ptr, ...)",
        "declare void @exit(i32)",
        "declare {i64, i1} @llvm.sadd.with.overflow.i64(i64, i64)",
    ]
    for ex in mod.externs:
        ps = ", ".join(f"{'zeroext ' if pt in ('u8', 'bool') else ''}{LLVM_TY[pt]}" for _, pt in ex.params)
        rt = f"{'zeroext ' if ex.ret in ('u8', 'bool') else ''}{LLVM_TY[ex.ret]}"
        decls.append(f"declare {rt} @{ex.c_sym}({ps})")

    fn_irs: list[str] = []
    intern_str("%lld\n")
    intern_str("%.6f\n")

    for fn in mod.functions:
        reg_i = [0]
        lbl_i = [0]
        allocas: list[str] = []
        lines: list[str] = []
        terminated = [False]

        def reg() -> str:
            reg_i[0] += 1
            return f"%r{reg_i[0]}"

        def lbl(pfx: str) -> str:
            lbl_i[0] += 1
            return f"{pfx}_{lbl_i[0]}"

        def emit(s: str) -> None:
            if not terminated[0]:
                lines.append("  " + s)

        def emit_lbl(name: str) -> None:
            lines.append(f"{name}:")
            terminated[0] = False

        def emit_trap(kind: str, expr_txt: str) -> None:
            msg = json.dumps({"contract_violation": kind, "fn": fn.name, "expr": expr_txt}) + "\n"
            sn, sl = intern_str(msg)
            p = reg()
            emit(f"{p} = getelementptr [{sl} x i8], ptr {sn}, i64 0, i64 0")
            emit(f"call i32 (ptr, ...) @printf(ptr {p})")
            emit("call void @exit(i32 101)")
            emit("unreachable")
            terminated[0] = True

        entry_env: dict[str, tuple[str, str]] = {}
        p_sig = []
        for pn, pt in fn.params:
            lt = LLVM_TY[pt]
            p_sig.append(f"{lt} %arg_{pn}")
            slot = f"%p_{pn}"
            allocas.append(f"  {slot} = alloca {lt}")
            emit(f"store {lt} %arg_{pn}, ptr {slot}")
            entry_env[pn] = (pt, slot)

        def gen(node: Any, env: dict[str, tuple[str, str]]) -> tuple[str, str]:
            if terminated[0]:
                return ("never", "")
            if isinstance(node, bool):
                return ("bool", "1" if node else "0")
            if isinstance(node, int):
                return ("i64", str(node))
            if isinstance(node, float):
                return ("f64", _llvm_f64_lit(node))
            if isinstance(node, StrLit):
                sn, sl = intern_str(node.value)
                r = reg()
                emit(f"{r} = getelementptr [{sl} x i8], ptr {sn}, i64 0, i64 0")
                return ("cstr", r)
            if isinstance(node, Sym):
                vt, ptr = env[node.name]
                r = reg()
                emit(f"{r} = load {LLVM_TY[vt]}, ptr {ptr}")
                return (vt, r)

            op = node[0].name
            args = node[1:]

            if op in ("let", "mut"):
                vn = args[0].name
                vt, val = gen(args[-1], env)
                if terminated[0]:
                    return ("never", "")
                slot = reg()
                allocas.append(f"  {slot} = alloca {LLVM_TY[vt]}")
                emit(f"store {LLVM_TY[vt]} {val}, ptr {slot}")
                env[vn] = (vt, slot)
                return ("void", "")

            if op == "set":
                vn = args[0].name
                vt, slot = env[vn]
                _, val = gen(args[1], env)
                if not terminated[0]:
                    emit(f"store {LLVM_TY[vt]} {val}, ptr {slot}")
                return ("void", "")

            if op == "do":
                sub = dict(env)
                res = ("void", "")
                for e in args:
                    res = gen(e, sub)
                    if terminated[0]:
                        return ("never", "")
                return res

            if op == "ret":
                if fn.ret == "void":
                    if tier == "fast":
                        for pc in fn.post:
                            _, cv = gen(pc, dict(entry_env))
                            ok_l, bad_l = lbl("post_ok"), lbl("post_bad")
                            emit(f"br i1 {cv}, label %{ok_l}, label %{bad_l}")
                            terminated[0] = True
                            emit_lbl(bad_l)
                            emit_trap("post", format_sexpr(pc))
                            emit_lbl(ok_l)
                    emit("ret void")
                    terminated[0] = True
                    return ("never", "")
                _, val = gen(args[0], env)
                if terminated[0]:
                    return ("never", "")
                if tier == "fast" and fn.post:
                    rs = reg()
                    allocas.append(f"  {rs} = alloca {LLVM_TY[fn.ret]}")
                    emit(f"store {LLVM_TY[fn.ret]} {val}, ptr {rs}")
                    pe = {**entry_env, "res": (fn.ret, rs)}
                    for pc in fn.post:
                        _, cv = gen(pc, pe)
                        ok_l, bad_l = lbl("post_ok"), lbl("post_bad")
                        emit(f"br i1 {cv}, label %{ok_l}, label %{bad_l}")
                        terminated[0] = True
                        emit_lbl(bad_l)
                        emit_trap("post", format_sexpr(pc))
                        emit_lbl(ok_l)
                emit(f"ret {LLVM_TY[fn.ret]} {val}")
                terminated[0] = True
                return ("never", "")

            if op == "if":
                _, cv = gen(args[0], env)
                if terminated[0]:
                    return ("never", "")
                l_th, l_el, l_mg = lbl("if_th"), lbl("if_el"), lbl("if_mg")
                if len(args) == 2:
                    emit(f"br i1 {cv}, label %{l_th}, label %{l_mg}")
                    terminated[0] = True
                    emit_lbl(l_th)
                    gen(args[1], dict(env))
                    if not terminated[0]:
                        emit(f"br label %{l_mg}")
                        terminated[0] = True
                    emit_lbl(l_mg)
                    return ("void", "")
                emit(f"br i1 {cv}, label %{l_th}, label %{l_el}")
                terminated[0] = True
                emit_lbl(l_th)
                t1, v1 = gen(args[1], dict(env))
                th_term = terminated[0]
                th_slot = None
                if not th_term and t1 in VALUE_TYPES:
                    th_slot = reg()
                    allocas.append(f"  {th_slot} = alloca {LLVM_TY[t1]}")
                    emit(f"store {LLVM_TY[t1]} {v1}, ptr {th_slot}")
                if not th_term:
                    emit(f"br label %{l_mg}")
                    terminated[0] = True
                emit_lbl(l_el)
                t2, v2 = gen(args[2], dict(env))
                el_term = terminated[0]
                res_t = t2 if th_term else (t1 if el_term else (t1 if t1 == t2 else "void"))
                if not el_term and res_t in VALUE_TYPES:
                    if th_slot is None:
                        th_slot = reg()
                        allocas.append(f"  {th_slot} = alloca {LLVM_TY[res_t]}")
                    emit(f"store {LLVM_TY[res_t]} {v2}, ptr {th_slot}")
                if not el_term:
                    emit(f"br label %{l_mg}")
                    terminated[0] = True
                if th_term and el_term:
                    terminated[0] = True
                    return ("never", "")
                emit_lbl(l_mg)
                if res_t in VALUE_TYPES and th_slot is not None:
                    out_r = reg()
                    emit(f"{out_r} = load {LLVM_TY[res_t]}, ptr {th_slot}")
                    return (res_t, out_r)
                return ("void", "")

            if op == "while":
                l_hd, l_bd, l_ex = lbl("wh_hd"), lbl("wh_bd"), lbl("wh_ex")
                emit(f"br label %{l_hd}")
                terminated[0] = True
                emit_lbl(l_hd)
                _, cv = gen(args[0], env)
                emit(f"br i1 {cv}, label %{l_bd}, label %{l_ex}")
                terminated[0] = True
                emit_lbl(l_bd)
                sub = dict(env)
                for e in args[1:]:
                    gen(e, sub)
                    if terminated[0]:
                        break
                if not terminated[0]:
                    emit(f"br label %{l_hd}")
                    terminated[0] = True
                emit_lbl(l_ex)
                return ("void", "")

            if op == "for":
                hdr = args[0]
                vn = hdr[0].name
                _, sv = gen(hdr[1], env)
                _, ev = gen(hdr[2], env)
                _, stv = gen(hdr[3], env) if len(hdr) == 4 else ("i64", "1")
                if terminated[0]:
                    return ("never", "")
                iv = reg()
                allocas.append(f"  {iv} = alloca i64")
                emit(f"store i64 {sv}, ptr {iv}")
                l_hd, l_bd, l_st, l_ex = lbl("fr_hd"), lbl("fr_bd"), lbl("fr_st"), lbl("fr_ex")
                is_zero = reg()
                emit(f"{is_zero} = icmp eq i64 {stv}, 0")
                emit(f"br i1 {is_zero}, label %{l_ex}, label %{l_hd}")
                terminated[0] = True
                emit_lbl(l_hd)
                cur = reg()
                emit(f"{cur} = load i64, ptr {iv}")
                is_pos = reg()
                c_pos = reg()
                c_neg = reg()
                cond = reg()
                emit(f"{is_pos} = icmp sgt i64 {stv}, 0")
                emit(f"{c_pos} = icmp slt i64 {cur}, {ev}")
                emit(f"{c_neg} = icmp sgt i64 {cur}, {ev}")
                emit(f"{cond} = select i1 {is_pos}, i1 {c_pos}, i1 {c_neg}")
                emit(f"br i1 {cond}, label %{l_bd}, label %{l_ex}")
                terminated[0] = True
                emit_lbl(l_bd)
                sub = {**env, vn: ("i64", iv)}
                for e in args[1:]:
                    gen(e, sub)
                    if terminated[0]:
                        break
                if not terminated[0]:
                    emit(f"br label %{l_st}")
                    terminated[0] = True
                emit_lbl(l_st)
                ov = reg()
                nxt_v = reg()
                ov_b = reg()
                emit(f"{ov} = call {{i64, i1}} @llvm.sadd.with.overflow.i64(i64 {cur}, i64 {stv})")
                emit(f"{nxt_v} = extractvalue {{i64, i1}} {ov}, 0")
                emit(f"{ov_b} = extractvalue {{i64, i1}} {ov}, 1")
                emit(f"store i64 {nxt_v}, ptr {iv}")
                emit(f"br i1 {ov_b}, label %{l_ex}, label %{l_hd}")
                terminated[0] = True
                emit_lbl(l_ex)
                return ("void", "")

            if op in ("&&", "||"):
                _, lv = gen(args[0], env)
                if terminated[0]:
                    return ("never", "")
                res_s = reg()
                allocas.append(f"  {res_s} = alloca i1")
                emit(f"store i1 {lv}, ptr {res_s}")
                l_rhs, l_end = lbl("lg_rhs"), lbl("lg_end")
                if op == "&&":
                    emit(f"br i1 {lv}, label %{l_rhs}, label %{l_end}")
                else:
                    emit(f"br i1 {lv}, label %{l_end}, label %{l_rhs}")
                terminated[0] = True
                emit_lbl(l_rhs)
                _, rv = gen(args[1], env)
                if not terminated[0]:
                    emit(f"store i1 {rv}, ptr {res_s}")
                    emit(f"br label %{l_end}")
                    terminated[0] = True
                emit_lbl(l_end)
                out_r = reg()
                emit(f"{out_r} = load i1, ptr {res_s}")
                return ("bool", out_r)

            if op == "!":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = xor i1 {v}, true")
                return ("bool", r)

            if op == "bnot":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = xor i64 {v}, -1")
                return ("i64", r)

            if op == "neg":
                t1, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = {'sub i64 0, ' if t1 == 'i64' else 'fneg double '}{v}")
                return (t1, r)

            if op in ("+", "-", "*", "/", "%", "band", "bor", "bxor", "shl", "shr", "ashr"):
                t1, v1 = gen(args[0], env)
                _, v2 = gen(args[1], env)
                if terminated[0]:
                    return ("never", "")
                r = reg()
                if t1 == "f64":
                    fop = {"+": "fadd contract", "-": "fsub contract", "*": "fmul contract", "/": "fdiv"}[op]
                    emit(f"{r} = {fop} double {v1}, {v2}")
                else:
                    iop = {
                        "+": "add", "-": "sub", "*": "mul", "/": "sdiv", "%": "srem",
                        "band": "and", "bor": "or", "bxor": "xor", "shl": "shl", "shr": "lshr", "ashr": "ashr",
                    }[op]
                    emit(f"{r} = {iop} i64 {v1}, {v2}")
                return (t1, r)

            if op in ("<", "<=", ">", ">=", "==", "!="):
                t1, v1 = gen(args[0], env)
                _, v2 = gen(args[1], env)
                if terminated[0]:
                    return ("never", "")
                r = reg()
                if t1 == "f64":
                    p = {"<": "olt", "<=": "ole", ">": "ogt", ">=": "oge", "==": "oeq", "!=": "une"}[op]
                    emit(f"{r} = fcmp {p} double {v1}, {v2}")
                elif t1 == "u8":
                    p = {"<": "ult", "<=": "ule", ">": "ugt", ">=": "uge", "==": "eq", "!=": "ne"}[op]
                    emit(f"{r} = icmp {p} i8 {v1}, {v2}")
                elif t1 == "bool":
                    p = {"==": "eq", "!=": "ne"}[op]
                    emit(f"{r} = icmp {p} i1 {v1}, {v2}")
                else:
                    p = {"<": "slt", "<=": "sle", ">": "sgt", ">=": "sge", "==": "eq", "!=": "ne"}[op]
                    emit(f"{r} = icmp {p} i64 {v1}, {v2}")
                return ("bool", r)

            if op == "i2f":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = sitofp i64 {v} to double")
                return ("f64", r)
            if op == "f2i":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = fptosi double {v} to i64")
                return ("i64", r)
            if op == "i2u8":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = trunc i64 {v} to i8")
                return ("u8", r)
            if op == "u82i":
                _, v = gen(args[0], env)
                r = reg()
                emit(f"{r} = zext i8 {v} to i64")
                return ("i64", r)

            if op in ("new_u8", "new_i64", "new_f64"):
                _, lv = gen(args[0], env)
                es = 1 if op == "new_u8" else 8
                r = reg()
                emit(f"{r} = call ptr @calloc(i64 {lv}, i64 {es})")
                return ({"new_u8": "buf_u8", "new_i64": "buf_i64", "new_f64": "buf_f64"}[op], r)

            if op == "free":
                _, bv = gen(args[0], env)
                emit(f"call void @free(ptr {bv})")
                return ("void", "")

            if op == "get":
                bt, bv = gen(args[0], env)
                _, iv = gen(args[1], env)
                et = {"buf_u8": "u8", "buf_i64": "i64", "buf_f64": "f64"}[bt]
                elt = LLVM_TY[et]
                gp, r = reg(), reg()
                emit(f"{gp} = getelementptr {elt}, ptr {bv}, i64 {iv}")
                emit(f"{r} = load {elt}, ptr {gp}")
                return (et, r)

            if op == "put":
                bt, bv = gen(args[0], env)
                _, iv = gen(args[1], env)
                vt, vv = gen(args[2], env)
                elt = LLVM_TY[vt]
                gp = reg()
                emit(f"{gp} = getelementptr {elt}, ptr {bv}, i64 {iv}")
                emit(f"store {elt} {vv}, ptr {gp}")
                return ("void", "")

            if op in ("print_i64", "print_f64"):
                _, vv = gen(args[0], env)
                fmt = "%lld\n" if op == "print_i64" else "%.6f\n"
                sn, sl = intern_str(fmt)
                p = reg()
                emit(f"{p} = getelementptr [{sl} x i8], ptr {sn}, i64 0, i64 0")
                emit(f"call i32 (ptr, ...) @printf(ptr {p}, {'i64' if op == 'print_i64' else 'double'} {vv})")
                return ("void", "")

            # Function or extern call
            ptypes, rtype, csym = sigs[op]
            is_ext = not csym.startswith("@krn_")
            cargs = []
            for a, pt in zip(args, ptypes):
                _, av = gen(a, env)
                if terminated[0]:
                    return ("never", "")
                zext = "zeroext " if (is_ext and pt in ("u8", "bool")) else ""
                cargs.append(f"{zext}{LLVM_TY[pt]} {av}")
            rt = f"{'zeroext ' if (is_ext and rtype in ('u8', 'bool')) else ''}{LLVM_TY[rtype]}"
            if rtype == "void":
                emit(f"call void {csym}({', '.join(cargs)})")
                return ("void", "")
            r = reg()
            emit(f"{r} = call {rt} {csym}({', '.join(cargs)})")
            return (rtype, r)

        if tier == "fast":
            for pc in fn.pre:
                _, cv = gen(pc, dict(entry_env))
                ok_l, bad_l = lbl("pre_ok"), lbl("pre_bad")
                emit(f"br i1 {cv}, label %{ok_l}, label %{bad_l}")
                terminated[0] = True
                emit_lbl(bad_l)
                emit_trap("pre", format_sexpr(pc))
                emit_lbl(ok_l)

        body_env = dict(entry_env)
        last = ("void", "")
        for e in fn.body:
            last = gen(e, body_env)
            if terminated[0]:
                break

        if not terminated[0]:
            if fn.ret == "void":
                if tier == "fast":
                    for pc in fn.post:
                        _, cv = gen(pc, dict(entry_env))
                        ok_l, bad_l = lbl("post_ok"), lbl("post_bad")
                        emit(f"br i1 {cv}, label %{ok_l}, label %{bad_l}")
                        terminated[0] = True
                        emit_lbl(bad_l)
                        emit_trap("post", format_sexpr(pc))
                        emit_lbl(ok_l)
                emit("ret void")
            else:
                if tier == "fast" and fn.post:
                    rs = reg()
                    allocas.append(f"  {rs} = alloca {LLVM_TY[fn.ret]}")
                    emit(f"store {LLVM_TY[fn.ret]} {last[1]}, ptr {rs}")
                    pe = {**entry_env, "res": (fn.ret, rs)}
                    for pc in fn.post:
                        _, cv = gen(pc, pe)
                        ok_l, bad_l = lbl("post_ok"), lbl("post_bad")
                        emit(f"br i1 {cv}, label %{ok_l}, label %{bad_l}")
                        terminated[0] = True
                        emit_lbl(bad_l)
                        emit_trap("post", format_sexpr(pc))
                        emit_lbl(ok_l)
                emit(f"ret {LLVM_TY[fn.ret]} {last[1]}")

        body_txt = "\n".join(["entry:", *allocas, *lines])
        fn_irs.append(f"define internal {LLVM_TY[fn.ret]} @krn_{fn.name}({', '.join(p_sig)}) {{\n{body_txt}\n}}")

    # C main wrapper passing argc/argv via extern helper if needed; standard Karyon main()
    main_ret = sigs["main"][1]
    if main_ret == "i64":
        c_main = "define i32 @main() {\nentry:\n  %r = call i64 @krn_main()\n  %c = trunc i64 %r to i32\n  ret i32 %c\n}"
    else:
        c_main = "define i32 @main() {\nentry:\n  call void @krn_main()\n  ret i32 0\n}"

    str_defs = []
    for s, (name, ln) in strings.items():
        esc, _ = _c_escape(s)
        str_defs.append(f'{name} = private unnamed_addr constant [{ln} x i8] c"{esc}"')

    return "\n\n".join([*str_defs, *decls, *fn_irs, c_main]) + "\n"


# ---------------------------------------------------------------------------
# Compact Binary + Zstd Chromatin Index (KIDX v2)
# ---------------------------------------------------------------------------

def _put_uvar(buf: bytearray, n: int) -> None:
    if n < 0:
        raise KfcError("E_INTERNAL", f"Negative uvarint: {n}")
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            buf.append(b | 0x80)
        else:
            buf.append(b)
            return


def _get_uvar(data: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while True:
        if pos >= len(data):
            raise KfcError("E_VERIFY", "Truncated uvarint in KIDX")
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return val, pos
        shift += 7
        if shift > 63:
            raise KfcError("E_VERIFY", "Overflow uvarint in KIDX")


def _put_str(buf: bytearray, s: str) -> None:
    b = s.encode("utf-8")
    _put_uvar(buf, len(b))
    buf.extend(b)


def _get_str(data: bytes, pos: int) -> tuple[str, int]:
    ln, pos = _get_uvar(data, pos)
    if pos + ln > len(data):
        raise KfcError("E_VERIFY", "Truncated string in KIDX")
    return data[pos : pos + ln].decode("utf-8"), pos + ln


def _eff_to_mask(effs: list[str]) -> int:
    m = 0
    for e in effs:
        m |= EFF_BITS[e]
    return m


def _mask_to_eff(m: int) -> list[str]:
    return sorted(e for e, bit in EFF_BITS.items() if (m & bit) != 0)


def encode_kidx(idx: dict[str, Any], compress: bool = True) -> tuple[bytes, int]:
    """Encode chromatin index + call graph into compact binary KIDX v2 (+ single-frame zstd-12)."""
    body = bytearray()
    _put_str(body, idx["format"])
    _put_str(body, idx["language"])
    _put_str(body, idx["module"])
    body.extend(bytes.fromhex(idx["merkle_root"]))
    _put_uvar(body, idx["preamble_slice"]["ast_offset"])
    _put_uvar(body, idx["preamble_slice"]["ast_zstd_len"])

    externs = idx.get("externs", [])
    ext_id = {ex["name"]: i for i, ex in enumerate(externs)}
    _put_uvar(body, len(externs))
    for ex in externs:
        _put_str(body, ex["name"])
        _put_str(body, ex["c_sym"])
        body.append(TYPE_TO_TAG[ex["ret"]])
        body.append(_eff_to_mask(ex["effects"]))
        _put_uvar(body, len(ex["params"]))
        for pn, pt in ex["params"]:
            _put_str(body, pn)
            body.append(TYPE_TO_TAG[pt])

    fns = idx["functions"]
    fn_id = {f["name"]: i for i, f in enumerate(fns)}
    _put_uvar(body, len(fns))
    for f in fns:
        _put_str(body, f["name"])
        body.extend(bytes.fromhex(f["hash"]))
        body.append(TYPE_TO_TAG[f["ret"]])
        body.append(_eff_to_mask(f["effects"]))
        _put_uvar(body, f["ast_offset"])
        _put_uvar(body, f["ast_zstd_len"])
        _put_uvar(body, len(f["params"]))
        for pn, pt in f["params"]:
            _put_str(body, pn)
            body.append(TYPE_TO_TAG[pt])
        _put_uvar(body, len(f["pre"]))
        for c in f["pre"]:
            _put_str(body, c)
        _put_uvar(body, len(f["post"]))
        for c in f["post"]:
            _put_str(body, c)
        cf = [fn_id[c] for c in f.get("calls_fns", []) if c in fn_id]
        _put_uvar(body, len(cf))
        for cid in cf:
            _put_uvar(body, cid)
        ce = [ext_id[c] for c in f.get("calls_externs", []) if c in ext_id]
        _put_uvar(body, len(ce))
        for eid in ce:
            _put_uvar(body, eid)

    raw_len = len(body)
    if compress:
        payload = zstd.compress(bytes(body), level=12)
        flags = KIDX_FLAG_ZSTD
    else:
        payload = bytes(body)
        flags = 0
    hdr = struct.pack("<4sBBHI", KIDX_MAGIC, KIDX_VERSION, flags, 0, raw_len)
    return hdr + payload, raw_len


def decode_kidx(raw: bytes) -> dict[str, Any]:
    """Decode KIDX v2 binary+zstd chromatin index (with seamless legacy JSON fallback)."""
    if not raw.startswith(KIDX_MAGIC):
        return json.loads(raw.decode("utf-8"))
    if len(raw) < 12:
        raise KfcError("E_VERIFY", "Truncated KIDX header")
    magic, ver, flags, resv, raw_len = struct.unpack("<4sBBHI", raw[:12])
    if magic != KIDX_MAGIC or ver != KIDX_VERSION or resv != 0:
        raise KfcError("E_VERIFY", f"Invalid KIDX header (ver={ver}, resv={resv})")
    body = _zstd_single_frame(raw[12:]) if (flags & KIDX_FLAG_ZSTD) else raw[12:]
    if len(body) != raw_len:
        raise KfcError("E_VERIFY", f"KIDX raw length mismatch: expected {raw_len}, got {len(body)}")

    pos = 0
    fmt, pos = _get_str(body, pos)
    lang, pos = _get_str(body, pos)
    mod_name, pos = _get_str(body, pos)
    if pos + 32 > len(body):
        raise KfcError("E_VERIFY", "Truncated merkle_root in KIDX")
    merkle_root = body[pos : pos + 32].hex()
    pos += 32
    pre_off, pos = _get_uvar(body, pos)
    pre_len, pos = _get_uvar(body, pos)

    n_ext, pos = _get_uvar(body, pos)
    externs: list[dict[str, Any]] = []
    for _ in range(n_ext):
        ename, pos = _get_str(body, pos)
        csym, pos = _get_str(body, pos)
        ret = TYPE_LIST[body[pos]]
        effs = _mask_to_eff(body[pos + 1])
        pos += 2
        np, pos = _get_uvar(body, pos)
        params = []
        for _ in range(np):
            pn, pos = _get_str(body, pos)
            pt = TYPE_LIST[body[pos]]
            pos += 1
            params.append([pn, pt])
        externs.append({"name": ename, "params": params, "ret": ret, "effects": effs, "c_sym": csym})

    n_fn, pos = _get_uvar(body, pos)
    raw_fns: list[tuple[dict[str, Any], list[int], list[int]]] = []
    for _ in range(n_fn):
        fname, pos = _get_str(body, pos)
        if pos + 32 > len(body):
            raise KfcError("E_VERIFY", "Truncated fn hash in KIDX")
        fhash = body[pos : pos + 32].hex()
        pos += 32
        ret = TYPE_LIST[body[pos]]
        effs = _mask_to_eff(body[pos + 1])
        pos += 2
        aoff, pos = _get_uvar(body, pos)
        alen, pos = _get_uvar(body, pos)
        np, pos = _get_uvar(body, pos)
        params = []
        for _ in range(np):
            pn, pos = _get_str(body, pos)
            pt = TYPE_LIST[body[pos]]
            pos += 1
            params.append([pn, pt])
        npre, pos = _get_uvar(body, pos)
        pre = []
        for _ in range(npre):
            c, pos = _get_str(body, pos)
            pre.append(c)
        npost, pos = _get_uvar(body, pos)
        post = []
        for _ in range(npost):
            c, pos = _get_str(body, pos)
            post.append(c)
        ncf, pos = _get_uvar(body, pos)
        cf_ids = []
        for _ in range(ncf):
            cid, pos = _get_uvar(body, pos)
            cf_ids.append(cid)
        nce, pos = _get_uvar(body, pos)
        ce_ids = []
        for _ in range(nce):
            eid, pos = _get_uvar(body, pos)
            ce_ids.append(eid)
        raw_fns.append((
            {
                "name": fname, "hash": fhash, "params": params, "ret": ret,
                "effects": effs, "pre": pre, "post": post,
                "ast_offset": aoff, "ast_zstd_len": alen,
            },
            cf_ids, ce_ids,
        ))
    if pos != len(body):
        raise KfcError("E_VERIFY", f"Trailing bytes in KIDX ({len(body) - pos})")

    fn_names = [f["name"] for f, _, _ in raw_fns]
    ext_names = [ex["name"] for ex in externs]
    functions = []
    for f, cf_ids, ce_ids in raw_fns:
        f["calls_fns"] = [fn_names[i] for i in cf_ids]
        f["calls_externs"] = [ext_names[i] for i in ce_ids]
        functions.append(f)

    return {
        "format": fmt,
        "language": lang,
        "module": mod_name,
        "merkle_root": merkle_root,
        "encoding": "kidx-v2-zstd" if (flags & KIDX_FLAG_ZSTD) else "kidx-v2-raw",
        "preamble_slice": {"ast_offset": pre_off, "ast_zstd_len": pre_len},
        "externs": externs,
        "order": fn_names,
        "functions": functions,
    }


def _zstd_single_frame(data: bytes) -> bytes:
    dec = zstd.ZstdDecompressor()
    out = dec.decompress(data)
    if not dec.eof or dec.unused_data:
        raise KfcError("E_VERIFY", "Invalid or multi-frame zstd slice")
    return out


# ---------------------------------------------------------------------------
# Format-2.2 Self-Carrying Chromatin ELF64 Build / Inspect / Unfold / Verify / Patch
# ---------------------------------------------------------------------------

def build_binary(
    src: str,
    out_path: Path,
    tier: str = "release",
    link_flags: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    mod = parse_module(src)
    check_module(mod)
    hash_module(mod)
    ir = emit_llvm_ir(mod, tier=tier)
    t_fe = time.perf_counter()

    # Pack preamble (externs) + per-function independent single-frame zstd-12 slices
    ast_blob = bytearray()
    raw_total = 0
    preamble_text = "\n".join(ex.canonical for ex in mod.externs)
    pre_bytes = preamble_text.encode("utf-8")
    pre_zstd = zstd.compress(pre_bytes, level=12)
    ast_blob.extend(pre_zstd)
    raw_total += len(pre_bytes)

    fn_entries: list[dict[str, Any]] = []
    for f in mod.functions:
        fb = f.canonical.encode("utf-8")
        fz = zstd.compress(fb, level=12)
        off = len(ast_blob)
        ast_blob.extend(fz)
        raw_total += len(fb)
        fn_entries.append({
            "name": f.name,
            "hash": f.hash_hex,
            "params": [[p, t] for p, t in f.params],
            "ret": f.ret,
            "effects": f.effects,
            "pre": [format_sexpr(c) for c in f.pre],
            "post": [format_sexpr(c) for c in f.post],
            "ast_offset": off,
            "ast_zstd_len": len(fz),
            "calls_fns": f.calls_fns,
            "calls_externs": f.calls_externs,
        })

    lflags = list(link_flags or [])
    opt_flags = ["-O0"] if tier == "fast" else ["-O3", "-march=native"]
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        ll_f = tdp / f"{mod.name}.ll"
        clean_bin = tdp / "clean_bin"
        ll_f.write_text(ir, encoding="utf-8")
        cmd = ["clang", *opt_flags, "-Wno-override-module", str(ll_f), *lflags, "-o", str(clean_bin)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise KfcError("E_LLVM", f"clang failed:\n{res.stderr.strip()}")
        t_cc = time.perf_counter()

        clean_secs = kbase.read_elf64_section_list(clean_bin)
        alloc_sha = kbase.hash_alloc_sections(clean_secs)
        clean_size = clean_bin.stat().st_size

        idx_obj = {
            "format": FORMAT_VERSION,
            "language": "karyon",
            "module": mod.name,
            "merkle_root": mod.merkle_root,
            "preamble_slice": {"ast_offset": 0, "ast_zstd_len": len(pre_zstd)},
            "externs": [
                {"name": ex.name, "params": [[p, t] for p, t in ex.params], "ret": ex.ret, "effects": ex.effects, "c_sym": ex.c_sym}
                for ex in mod.externs
            ],
            "order": [f.name for f in mod.functions],
            "functions": fn_entries,
        }
        idx_json_bytes = len(json.dumps(idx_obj, separators=(",", ":")).encode("utf-8"))
        idx_payload, idx_bin_raw_bytes = encode_kidx(idx_obj, compress=True)

        prov_payload = json.dumps({
            "format": FORMAT_VERSION,
            "language": "karyon",
            "module": mod.name,
            "merkle_root": mod.merkle_root,
            "alloc_sections_sha256": alloc_sha,
            "tier": tier,
            "target_arch": platform.machine(),
            "clang": kbase.get_clang_version(),
            "link_flags": lflags,
            "idx_encoding": "kidx-v2-zstd",
            "idx_raw_bin_bytes": idx_bin_raw_bytes,
            "idx_zstd_bytes": len(idx_payload),
            "ast_embedded": True,
            "ast_raw_bytes": raw_total,
            "ast_zstd_bytes": len(ast_blob),
            "snapshot_uri": f"karyon://merkle/{mod.merkle_root}",
        }, separators=(",", ":")).encode("utf-8")

        idx_f, ast_f, prov_f = tdp / "k.idx", tdp / "k.ast", tdp / "k.prov"
        idx_f.write_bytes(idx_payload)
        ast_f.write_bytes(bytes(ast_blob))
        prov_f.write_bytes(prov_payload)

        oc = subprocess.run([
            "objcopy",
            "--add-section", f".karyon.prov={prov_f}", "--set-section-flags", ".karyon.prov=contents,readonly",
            "--add-section", f".karyon.idx={idx_f}", "--set-section-flags", ".karyon.idx=contents,readonly",
            "--add-section", f".karyon.ast={ast_f}", "--set-section-flags", ".karyon.ast=contents,readonly",
            str(clean_bin), str(out_path),
        ], capture_output=True, text=True)
        if oc.returncode != 0:
            raise KfcError("E_PACK", f"objcopy failed: {oc.stderr.strip()}")
        os.chmod(out_path, 0o755)
        t_pack = time.perf_counter()

    return {
        "ok": True,
        "output": str(out_path),
        "module": mod.name,
        "functions": len(mod.functions),
        "externs": len(mod.externs),
        "merkle_root": mod.merkle_root,
        "alloc_sections_sha256": alloc_sha,
        "sizes": {
            "clean_elf_bytes": clean_size,
            "final_elf_bytes": out_path.stat().st_size,
            "disk_delta_bytes": out_path.stat().st_size - clean_size,
            "idx_bytes": len(idx_payload),
            "idx_raw_bin_bytes": idx_bin_raw_bytes,
            "idx_equiv_json_bytes": idx_json_bytes,
            "ast_raw_bytes": raw_total,
            "ast_zstd_bytes": len(ast_blob),
            "prov_bytes": len(prov_payload),
        },
        "timings_ms": {
            "frontend_ms": round((t_fe - t0) * 1000, 2),
            "clang_ms": round((t_cc - t_fe) * 1000, 2),
            "pack_ms": round((t_pack - t_cc) * 1000, 2),
            "total_ms": round((t_pack - t0) * 1000, 2),
        },
    }


def read_idx_prov_only(bin_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    with bin_path.open("rb", buffering=0) as f:
        fd = f.fileno()
        hdrs, _ = kbase.read_elf64_headers_and_machine(fd)
        by_name = {h.name: h for h in hdrs}
        prov = json.loads(kbase._pread_exact(fd, by_name[".karyon.prov"].sh_offset, by_name[".karyon.prov"].sh_size))
        idx = decode_kidx(kbase._pread_exact(fd, by_name[".karyon.idx"].sh_offset, by_name[".karyon.idx"].sh_size))
        return idx, prov


def scope_index(idx: dict[str, Any], target: str | None = None, depth: int = 1, effect_filter: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[str]], str]:
    """Filter chromatin index by call-graph neighborhood (--scope/--depth) and/or static effect."""
    all_fns = idx["functions"]
    all_exts = idx.get("externs", [])
    fn_by_name = {f["name"]: f for f in all_fns}
    ext_by_name = {e["name"]: e for e in all_exts}

    # Build reverse caller edges from stored call graph
    callers: dict[str, list[str]] = {f["name"]: [] for f in all_fns}
    ext_callers: dict[str, list[str]] = {e["name"]: [] for e in all_exts}
    for f in all_fns:
        for c in f.get("calls_fns", []):
            if c in callers:
                callers[c].append(f["name"])
        for ce in f.get("calls_externs", []):
            if ce in ext_callers:
                ext_callers[ce].append(f["name"])

    if target is None and effect_filter is None:
        return all_fns, all_exts, callers, ""

    selected_fns: set[str] = set()
    selected_exts: set[str] = set()
    label_parts: list[str] = []

    if target is not None:
        # Resolve exact name, hash prefix, or extern name
        fn_hits = [f["name"] for f in all_fns if f["name"] == target or f["hash"].startswith(target)]
        ext_hits = [e["name"] for e in all_exts if e["name"] == target]
        if not fn_hits and not ext_hits:
            raise KfcError("E_NOTFOUND", f"No function or extern matching scope '{target}'")
        if len(fn_hits) > 1:
            raise KfcError("E_AMBIGUOUS", f"Ambiguous scope '{target}': {fn_hits}")
        frontier_fns: set[str] = set(fn_hits)
        if ext_hits:
            selected_exts.update(ext_hits)
            frontier_fns.update(ext_callers[ext_hits[0]])
        selected_fns.update(frontier_fns)
        for _ in range(max(0, depth)):
            nxt: set[str] = set()
            for fn_n in list(frontier_fns):
                fobj = fn_by_name[fn_n]
                for c in fobj.get("calls_fns", []):
                    if c not in selected_fns:
                        nxt.add(c)
                for c in callers.get(fn_n, []):
                    if c not in selected_fns:
                        nxt.add(c)
                for ce in fobj.get("calls_externs", []):
                    selected_exts.add(ce)
            selected_fns.update(nxt)
            frontier_fns = nxt
        focus = fn_hits[0] if fn_hits else ext_hits[0]
        label_parts.append(f"scope {focus} depth={depth}")
    else:
        selected_fns = set(fn_by_name)
        selected_exts = set(ext_by_name)

    if effect_filter is not None:
        if effect_filter == "pure":
            selected_fns = {n for n in selected_fns if not fn_by_name[n]["effects"]}
            selected_exts = {n for n in selected_exts if not ext_by_name[n]["effects"]}
        else:
            selected_fns = {n for n in selected_fns if effect_filter in fn_by_name[n]["effects"]}
            selected_exts = {n for n in selected_exts if effect_filter in ext_by_name[n]["effects"]}
        label_parts.append(f"effect={effect_filter}")

    kept_fns = [f for f in all_fns if f["name"] in selected_fns]
    kept_exts = [e for e in all_exts if e["name"] in selected_exts]
    label_parts.append(f"shown={len(kept_fns)}/{len(all_fns)}_fns {len(kept_exts)}/{len(all_exts)}_externs")
    return kept_fns, kept_exts, callers, " (" + " ".join(label_parts) + ")"


def format_agent_idx(idx: dict[str, Any], scope: str | None = None, depth: int = 1, effect_filter: str | None = None, show_edges: bool = False) -> str:
    kept_fns, kept_exts, callers, scope_hdr = scope_index(idx, scope, depth, effect_filter)
    lines = [f"(idx {idx['module']} #{idx['merkle_root'][:12]}{scope_hdr}"]
    for ex in kept_exts:
        ps = " ".join(f"({p} {t})" for p, t in ex["params"])
        ef = " ".join(ex["effects"])
        lines.append(f'  (extern {ex["name"]} ({ps}) {ex["ret"]} ({ef}) "{ex["c_sym"]}")')
    for f in kept_fns:
        ps = " ".join(f"({p} {t})" for p, t in f["params"])
        ef = " ".join(f["effects"])
        ct = "".join(f" (pre {c})" for c in f["pre"]) + "".join(f" (post {c})" for c in f["post"])
        edge_s = ""
        if show_edges or scope is not None:
            callees = f.get("calls_fns", []) + f.get("calls_externs", [])
            clrs = callers.get(f["name"], [])
            if callees:
                edge_s += f" (calls {' '.join(callees)})"
            if clrs:
                edge_s += f" (callers {' '.join(clrs)})"
        lines.append(f"  (sig {f['name']} ({ps}) {f['ret']} ({ef}){ct}{edge_s} #{f['hash'][:8]})")
    lines[-1] += ")"
    return "\n".join(lines)


def unfold_slice(bin_path: Path, target: str) -> dict[str, Any]:
    with bin_path.open("rb", buffering=0) as f:
        fd = f.fileno()
        hdrs, _ = kbase.read_elf64_headers_and_machine(fd)
        by_name = {h.name: h for h in hdrs}
        idx = decode_kidx(kbase._pread_exact(fd, by_name[".karyon.idx"].sh_offset, by_name[".karyon.idx"].sh_size))
        ast_sh = by_name[".karyon.ast"]
        matches = [fn for fn in idx["functions"] if fn["name"] == target or fn["hash"].startswith(target)]
        if not matches:
            raise KfcError("E_NOTFOUND", f"No function matching '{target}'")
        if len(matches) > 1:
            raise KfcError("E_AMBIGUOUS", f"Ambiguous target '{target}'")
        fn = matches[0]
        raw_z = kbase._pread_exact(fd, ast_sh.sh_offset + fn["ast_offset"], fn["ast_zstd_len"])
        src = _zstd_single_frame(raw_z).decode("utf-8")
        return {
            "name": fn["name"],
            "hash": fn["hash"],
            "zstd_bytes_read": fn["ast_zstd_len"],
            "total_ast_section_bytes": ast_sh.sh_size,
            "canonical_source": src,
        }


def verify_binary(bin_path: Path) -> dict[str, Any]:
    secs, e_machine = kbase.read_elf64_section_list_with_machine(bin_path)
    by_name = {s.name: s for s in secs}
    ksecs = [s for s in secs if s.name.startswith(".karyon.")]
    non_alloc_ok = len(ksecs) == len({s.name for s in ksecs}) and all((s.sh_flags & kbase.SHF_ALLOC) == 0 for s in ksecs)
    prov = json.loads(by_name[".karyon.prov"].data.decode("utf-8"))
    idx_raw = by_name[".karyon.idx"].data
    idx = decode_kidx(idx_raw)
    ast_bytes = by_name[".karyon.ast"].data
    alloc_ok = kbase.hash_alloc_sections(secs) == prov.get("alloc_sections_sha256")
    arch_ok = kbase.ELF_MACHINE_NAMES.get(e_machine) == prov.get("target_arch")

    slices = [("__preamble__", idx["preamble_slice"]["ast_offset"], idx["preamble_slice"]["ast_zstd_len"])] + [
        (f["name"], f["ast_offset"], f["ast_zstd_len"]) for f in idx["functions"]
    ]
    slices.sort(key=lambda x: x[1])
    pos = 0
    slices_ok = True
    unpacked: dict[str, str] = {}
    for name, off, ln in slices:
        if off != pos or off + ln > len(ast_bytes):
            slices_ok = False
            break
        try:
            unpacked[name] = _zstd_single_frame(ast_bytes[off : off + ln]).decode("utf-8")
        except Exception:
            slices_ok = False
            break
        pos += ln
    if pos != len(ast_bytes):
        slices_ok = False

    merkle_ok = False
    idx_ok = False
    if slices_ok:
        mod_src = f"(mod {idx['module']}\n{unpacked['__preamble__']}\n" + "\n".join(unpacked[n] for n in idx["order"]) + "\n)"
        mod = parse_module(mod_src)
        check_module(mod)
        hash_module(mod)
        merkle_ok = (mod.merkle_root == prov.get("merkle_root") == idx.get("merkle_root"))
        fn_by_name = {f.name: f for f in mod.functions}
        idx_ok = all(
            f["name"] in fn_by_name
            and fn_by_name[f["name"]].hash_hex == f["hash"]
            and fn_by_name[f["name"]].effects == f["effects"]
            and fn_by_name[f["name"]].calls_fns == f.get("calls_fns", fn_by_name[f["name"]].calls_fns)
            and fn_by_name[f["name"]].calls_externs == f.get("calls_externs", fn_by_name[f["name"]].calls_externs)
            for f in idx["functions"]
        )

    ok = all([non_alloc_ok, alloc_ok, arch_ok, slices_ok, merkle_ok, idx_ok])
    return {
        "ok": ok,
        "format": prov.get("format"),
        "idx_encoding": idx.get("encoding", "json"),
        "idx_bytes": len(idx_raw),
        "ast_bytes": len(ast_bytes),
        "module": idx.get("module"),
        "functions": len(idx.get("functions", [])),
        "non_alloc_flags_ok": non_alloc_ok,
        "alloc_sections_digest_ok": alloc_ok,
        "target_arch_ok": arch_ok,
        "slices_single_frame_ok": slices_ok,
        "ast_merkle_verified": merkle_ok,
        "idx_matches_ast": idx_ok,
        "merkle_root": prov.get("merkle_root"),
    }


def patch_binary(bin_path: Path, target: str, patch_file: Path, out_path: Path) -> dict[str, Any]:
    secs = kbase.read_elf64_sections(bin_path)
    prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
    idx = decode_kidx(secs[".karyon.idx"].data)
    ast_bytes = secs[".karyon.ast"].data
    matches = [fn for fn in idx["functions"] if fn["name"] == target or fn["hash"].startswith(target)]
    if len(matches) != 1:
        raise KfcError("E_NOTFOUND" if not matches else "E_AMBIGUOUS", f"Target '{target}' matched {len(matches)} functions")
    victim = matches[0]["name"]

    pre_sl = idx["preamble_slice"]
    preamble = _zstd_single_frame(ast_bytes[pre_sl["ast_offset"] : pre_sl["ast_offset"] + pre_sl["ast_zstd_len"]]).decode("utf-8")
    new_fn_src = patch_file.read_text(encoding="utf-8").strip()
    fn_srcs: list[str] = []
    for f in idx["functions"]:
        if f["name"] == victim:
            fn_srcs.append(new_fn_src)
        else:
            fn_srcs.append(_zstd_single_frame(ast_bytes[f["ast_offset"] : f["ast_offset"] + f["ast_zstd_len"]]).decode("utf-8"))
    rebuilt_src = f"(mod {idx['module']}\n{preamble}\n" + "\n".join(fn_srcs) + "\n)"
    return build_binary(rebuilt_src, out_path, tier=prov.get("tier", "release"), link_flags=prov.get("link_flags", []))


def main() -> int:
    ap = argparse.ArgumentParser(description="Karyon Systems Compiler (Format 2.1-sys)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build")
    pb.add_argument("src", type=Path)
    pb.add_argument("-o", "--output", type=Path, required=True)
    pb.add_argument("--tier", choices=["fast", "release"], default="release")
    pb.add_argument("-L", action="append", default=[], dest="libdirs")
    pb.add_argument("-l", action="append", default=[], dest="libs")
    pb.add_argument("--rpath", action="append", default=[])

    pi = sub.add_parser("inspect")
    pi.add_argument("binary", type=Path)
    pi.add_argument("--agent", action="store_true")
    pi.add_argument("--scope", default=None, help="Center call-graph neighborhood on function, hash prefix, or extern")
    pi.add_argument("--depth", type=int, default=1, help="Call-graph BFS hops around --scope (default: 1)")
    pi.add_argument("--effect", choices=["pure", "alloc", "write", "io", "sys"], default=None, help="Filter by static effect")
    pi.add_argument("--calls", action="store_true", help="Include (calls ...) and (callers ...) annotations")

    pu = sub.add_parser("unfold")
    pu.add_argument("binary", type=Path)
    pu.add_argument("target")

    pv = sub.add_parser("verify")
    pv.add_argument("binary", type=Path)

    pp = sub.add_parser("patch")
    pp.add_argument("binary", type=Path)
    pp.add_argument("target")
    pp.add_argument("patch_file", type=Path)
    pp.add_argument("-o", "--output", type=Path, required=True)

    args = ap.parse_args()
    try:
        if args.cmd == "build":
            lf = [f"-L{d}" for d in args.libdirs] + [f"-l{l}" for l in args.libs] + [f"-Wl,-rpath,{r}" for r in args.rpath]
            res = build_binary(args.src.read_text(encoding="utf-8"), args.output, tier=args.tier, link_flags=lf)
            print(json.dumps(res, indent=2))
        elif args.cmd == "inspect":
            idx, prov = read_idx_prov_only(args.binary)
            if args.agent:
                print(format_agent_idx(idx, scope=args.scope, depth=args.depth, effect_filter=args.effect, show_edges=args.calls))
            else:
                kept_fns, kept_exts, _, _ = scope_index(idx, args.scope, args.depth, args.effect)
                out_idx = {**idx, "functions": kept_fns, "externs": kept_exts}
                print(json.dumps({"idx": out_idx, "prov": prov}, indent=2))
        elif args.cmd == "unfold":
            print(json.dumps(unfold_slice(args.binary, args.target), indent=2))
        elif args.cmd == "verify":
            res = verify_binary(args.binary)
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1
        elif args.cmd == "patch":
            res = patch_binary(args.binary, args.target, args.patch_file, args.output)
            print(json.dumps(res, indent=2))
        return 0
    except KfcError as exc:
        print(json.dumps({"ok": False, "error": exc.to_dict()}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
