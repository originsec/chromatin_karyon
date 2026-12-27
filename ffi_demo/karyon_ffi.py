#!/usr/bin/env python3
"""Karyon FFI Extension Prototype: adds C-ABI (extern ...), cstr string literals,
(net) effect boundary, and shared-object (.so) linking on top of Karyon's self-carrying ELF64 model.

Explicit prototype scope:
- Supports i64/f64/u8/bool/void/buf_u8/buf_f64/cstr ABI types (32-bit int or C structs need a thin C shim).
- Contracts (pre/post) are parsed & typechecked as pure () expressions and recorded in .karyon.idx,
  but runtime contract traps are NOT emitted by this minimal FFI prototype.
- Exposes `build` and `inspect` only (no verify/unfold/patch CLI subcommands or SHF_ALLOC digest).
- Function hashes hash canonical source text directly (no alpha-normalization / Tarjan SCC).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
from compression import zstd
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VALID_TYPES = {"i64", "f64", "u8", "bool", "void", "buf_u8", "buf_f64", "cstr"}
VALUE_TYPES = VALID_TYPES - {"void"}
VALID_EFFECTS = {"alloc", "write", "io", "net"}
LLVM_TY = {
    "i64": "i64", "f64": "double", "u8": "i8", "bool": "i1",
    "void": "void", "buf_u8": "ptr", "buf_f64": "ptr", "cstr": "ptr",
}


class FfiError(Exception):
    pass


@dataclass
class StrLit:
    value: str


@dataclass
class Sym:
    name: str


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
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 2
                else:
                    j += 1
            if j >= n:
                raise FfiError("Unterminated string literal")
            raw_lit = src[i : j + 1]
            try:
                val = json.loads(raw_lit)
                val.encode("utf-8")
            except Exception as exc:
                raise FfiError(f"Invalid string literal {raw_lit}: {exc}") from exc
            toks.append(("STR", val))
            i = j + 1
        else:
            j = i
            while j < n and not src[j].isspace() and src[j] not in "();\"":
                j += 1
            word = src[i:j]
            if re.fullmatch(r"-?\d+", word):
                iv = int(word)
                if iv < -(1 << 63) or iv > (1 << 63) - 1:
                    raise FfiError(f"i64 literal out of range: {word}")
                toks.append(("INT", iv))
            elif word in ("true", "false"):
                toks.append(("BOOL", word == "true"))
            else:
                toks.append(("SYM", word))
            i = j
    return toks


def parse(src: str) -> Any:
    toks = tokenize(src)
    pos = 0

    def read() -> Any:
        nonlocal pos
        if pos >= len(toks):
            raise FfiError("Unexpected EOF")
        k, v = toks[pos]
        pos += 1
        if k == "(":
            lst = []
            while pos < len(toks) and toks[pos][0] != ")":
                lst.append(read())
            if pos >= len(toks):
                raise FfiError("Unclosed '('")
            pos += 1
            return lst
        if k == ")":
            raise FfiError("Unexpected ')'")
        if k == "STR":
            return StrLit(v)
        if k == "SYM":
            return Sym(v)
        return v

    form = read()
    if pos != len(toks):
        raise FfiError("Trailing tokens")
    return form


def canon(e: Any) -> str:
    if isinstance(e, list):
        return "(" + " ".join(canon(x) for x in e) + ")"
    if isinstance(e, StrLit):
        return json.dumps(e.value, ensure_ascii=False)
    if isinstance(e, Sym):
        return e.name
    if isinstance(e, bool):
        return "true" if e else "false"
    return str(e)


@dataclass
class ExternDecl:
    name: str
    params: list[tuple[str, str]]
    ret: str
    effects: list[str]
    c_sym: str
    raw: list[Any]


@dataclass
class FnDecl:
    name: str
    params: list[tuple[str, str]]
    ret: str
    effects: list[str]
    pres: list[Any]
    posts: list[Any]
    body: list[Any]
    raw: list[Any]
    hash_hex: str = ""


@dataclass
class FfiModule:
    name: str
    externs: list[ExternDecl]
    fns: list[FnDecl]
    merkle_root: str = ""


def parse_params(ps: Any, owner: str) -> list[tuple[str, str]]:
    if not isinstance(ps, list):
        raise FfiError(f"{owner}: params must be a list")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for p in ps:
        if not isinstance(p, list) or len(p) != 2 or not isinstance(p[0], Sym) or not isinstance(p[1], Sym):
            raise FfiError(f"{owner}: invalid param {p}")
        pname, ptype = p[0].name, p[1].name
        if ptype not in VALUE_TYPES:
            raise FfiError(f"{owner}: invalid param type {ptype}")
        if pname in seen:
            raise FfiError(f"{owner}: duplicate param {pname}")
        seen.add(pname)
        out.append((pname, ptype))
    return out


def parse_module(src: str) -> FfiModule:
    top = parse(src)
    if not isinstance(top, list) or len(top) < 3 or not isinstance(top[0], Sym) or top[0].name != "mod":
        raise FfiError("Expected (mod <name> ...)")
    mod_name = top[1].name
    externs, fns = [], []
    seen_top: set[str] = set()
    for item in top[2:]:
        head = item[0].name
        if head == "extern":
            if len(item) != 6:
                raise FfiError("extern expects 5 arguments")
            _, nm, ps, rt, efs, csym = item
            if nm.name in seen_top:
                raise FfiError(f"Duplicate top-level symbol '{nm.name}'")
            seen_top.add(nm.name)
            params = parse_params(ps, nm.name)
            if rt.name not in VALID_TYPES:
                raise FfiError(f"{nm.name}: invalid return type {rt.name}")
            effects = sorted(e.name for e in efs)
            for ef in effects:
                if ef not in VALID_EFFECTS:
                    raise FfiError(f"Unknown effect {ef}")
            if not isinstance(csym, StrLit):
                raise FfiError(f"{nm.name}: C symbol must be a string literal")
            externs.append(ExternDecl(nm.name, params, rt.name, effects, csym.value, item))
        elif head == "fn":
            if len(item) < 6:
                raise FfiError("fn expects header and body")
            _, nm, ps, rt, efs, *rest = item
            if nm.name in seen_top:
                raise FfiError(f"Duplicate top-level symbol '{nm.name}'")
            seen_top.add(nm.name)
            params = parse_params(ps, nm.name)
            if rt.name not in VALID_TYPES:
                raise FfiError(f"{nm.name}: invalid return type {rt.name}")
            if nm.name == "main" and (params or rt.name != "i64"):
                raise FfiError("Entrypoint 'main' must take () and return i64")
            effects = sorted(e.name for e in efs)
            for ef in effects:
                if ef not in VALID_EFFECTS:
                    raise FfiError(f"Unknown effect {ef}")
            pres, posts, body = [], [], []
            seen_body = False
            for expr in rest:
                if isinstance(expr, list) and expr and isinstance(expr[0], Sym) and expr[0].name in ("pre", "post"):
                    if seen_body:
                        raise FfiError(f"{nm.name}: contracts must precede body expressions")
                    if len(expr) != 2:
                        raise FfiError(f"{nm.name}: {expr[0].name} expects exactly 1 expression")
                    if expr[0].name == "pre":
                        pres.append(expr[1])
                    else:
                        posts.append(expr[1])
                else:
                    seen_body = True
                    body.append(expr)
            if not body:
                raise FfiError(f"{nm.name}: empty body")
            fns.append(FnDecl(nm.name, params, rt.name, effects, pres, posts, body, item))
        else:
            raise FfiError(f"Unexpected top-level form {head}")
    return FfiModule(mod_name, externs, fns)


def check_and_hash(mod: FfiModule) -> None:
    sigs: dict[str, tuple[list[str], str, set[str]]] = {}
    for ex in mod.externs:
        sigs[ex.name] = ([t for _, t in ex.params], ex.ret, set(ex.effects))
    for fn in mod.fns:
        sigs[fn.name] = ([t for _, t in fn.params], fn.ret, set(fn.effects))

    def check_expr(
        e: Any, env: dict[str, tuple[str, bool]], effs: set[str], ret_ty: str, fn_name: str, in_contract: bool = False
    ) -> str:
        if isinstance(e, bool):
            return "bool"
        if isinstance(e, int):
            return "i64"
        if isinstance(e, StrLit):
            return "cstr"
        if isinstance(e, Sym):
            if e.name not in env:
                raise FfiError(f"{fn_name}: undefined symbol {e.name}")
            return env[e.name][0]
        op = e[0].name
        args = e[1:]
        if op in ("let", "mut"):
            if in_contract:
                raise FfiError(f"{fn_name}: {op} forbidden in contract")
            if len(args) != 2:
                raise FfiError(f"{fn_name}: {op} expects 2 args")
            nm = args[0].name
            t = check_expr(args[1], env, effs, ret_ty, fn_name, in_contract)
            if t == "void":
                raise FfiError(f"{fn_name}: cannot bind void to {nm}")
            env[nm] = (t, op == "mut")
            return "void"
        if op == "set":
            if in_contract:
                raise FfiError(f"{fn_name}: set forbidden in contract")
            if len(args) != 2:
                raise FfiError(f"{fn_name}: set expects 2 args")
            nm = args[0].name
            if nm not in env or not env[nm][1]:
                raise FfiError(f"{fn_name}: cannot set {nm}")
            t = check_expr(args[1], env, effs, ret_ty, fn_name, in_contract)
            if t != env[nm][0]:
                raise FfiError(f"{fn_name}: type mismatch in set {nm}")
            return "void"
        if op in ("+", "-", "*", "/", "%"):
            if len(args) != 2:
                raise FfiError(f"{fn_name}: {op} expects 2 args")
            for a in args:
                if check_expr(a, env, effs, ret_ty, fn_name, in_contract) != "i64":
                    raise FfiError(f"{fn_name}: {op} expects i64")
            return "i64"
        if op in ("<", "<=", ">", ">=", "==", "!="):
            if len(args) != 2:
                raise FfiError(f"{fn_name}: {op} expects 2 args")
            t0 = check_expr(args[0], env, effs, ret_ty, fn_name, in_contract)
            t1 = check_expr(args[1], env, effs, ret_ty, fn_name, in_contract)
            if t0 != t1 or t0 not in ("i64", "u8", "bool"):
                raise FfiError(f"{fn_name}: invalid cmp types {t0} vs {t1}")
            if t0 == "bool" and op not in ("==", "!="):
                raise FfiError(f"{fn_name}: cannot order bool with {op}")
            return "bool"
        if op in ("&&", "||"):
            if len(args) != 2:
                raise FfiError(f"{fn_name}: {op} expects 2 args")
            for a in args:
                if check_expr(a, env, effs, ret_ty, fn_name, in_contract) != "bool":
                    raise FfiError(f"{fn_name}: {op} expects bool")
            return "bool"
        if op == "if":
            if len(args) not in (2, 3):
                raise FfiError(f"{fn_name}: if expects 2 or 3 args")
            if check_expr(args[0], env, effs, ret_ty, fn_name, in_contract) != "bool":
                raise FfiError(f"{fn_name}: if cond must be bool")
            t1 = check_expr(args[1], dict(env), effs, ret_ty, fn_name, in_contract)
            if len(args) == 3:
                t2 = check_expr(args[2], dict(env), effs, ret_ty, fn_name, in_contract)
                r1, r2 = _always_returns(args[1]), _always_returns(args[2])
                if r1 and r2:
                    return ret_ty
                if r1:
                    return t2
                if r2:
                    return t1
                return t1 if t1 == t2 else "void"
            return "void"
        if op == "while":
            if in_contract or len(args) < 2:
                raise FfiError(f"{fn_name}: invalid while")
            if check_expr(args[0], env, effs, ret_ty, fn_name, in_contract) != "bool":
                raise FfiError(f"{fn_name}: while cond must be bool")
            sc = dict(env)
            for b in args[1:]:
                check_expr(b, sc, effs, ret_ty, fn_name, in_contract)
            return "void"
        if op == "do":
            if in_contract:
                raise FfiError(f"{fn_name}: do forbidden in contract")
            sc = dict(env)
            last = "void"
            for b in args:
                last = check_expr(b, sc, effs, ret_ty, fn_name, in_contract)
            return last
        if op == "ret":
            if in_contract or len(args) != 1:
                raise FfiError(f"{fn_name}: invalid ret")
            t = check_expr(args[0], env, effs, ret_ty, fn_name, in_contract)
            if t != ret_ty:
                raise FfiError(f"{fn_name}: ret type {t} != {ret_ty}")
            return ret_ty
        if op == "new_u8":
            if "alloc" not in effs or len(args) != 1:
                raise FfiError(f"{fn_name}: new_u8 requires alloc and 1 arg")
            if check_expr(args[0], env, effs, ret_ty, fn_name, in_contract) != "i64":
                raise FfiError(f"{fn_name}: new_u8 expects i64")
            return "buf_u8"
        if op == "free":
            if "alloc" not in effs or len(args) != 1:
                raise FfiError(f"{fn_name}: free requires alloc and 1 arg")
            bt = check_expr(args[0], env, effs, ret_ty, fn_name, in_contract)
            if bt not in ("buf_u8", "buf_f64"):
                raise FfiError(f"{fn_name}: free expects buffer, got {bt}")
            return "void"
        if op == "print_i64":
            if "io" not in effs or len(args) != 1:
                raise FfiError(f"{fn_name}: print_i64 requires io and 1 arg")
            if check_expr(args[0], env, effs, ret_ty, fn_name, in_contract) != "i64":
                raise FfiError(f"{fn_name}: print_i64 expects i64")
            return "void"
        if op in sigs:
            ptys, rt, ceffs = sigs[op]
            if not ceffs.issubset(effs):
                raise FfiError(f"{fn_name}: call to {op} requires effects {sorted(ceffs - effs)} not in {sorted(effs)}")
            if len(args) != len(ptys):
                raise FfiError(f"{fn_name}: arity mismatch calling {op}")
            for a, pt in zip(args, ptys):
                at = check_expr(a, env, effs, ret_ty, fn_name, in_contract)
                if at != pt:
                    raise FfiError(f"{fn_name}: arg mismatch calling {op}: {at} vs {pt}")
            return rt
        raise FfiError(f"{fn_name}: unknown form {op}")

    for fn in mod.fns:
        base_env = {p: (t, False) for p, t in fn.params}
        for p in fn.pres:
            if check_expr(p, dict(base_env), set(), fn.ret, fn.name, in_contract=True) != "bool":
                raise FfiError(f"{fn.name}: pre must be pure bool")
        post_env = dict(base_env)
        post_env["res"] = (fn.ret, False)
        for p in fn.posts:
            if check_expr(p, post_env, set(), fn.ret, fn.name, in_contract=True) != "bool":
                raise FfiError(f"{fn.name}: post must be pure bool")
        env = dict(base_env)
        last = "void"
        for b in fn.body:
            last = check_expr(b, env, set(fn.effects), fn.ret, fn.name)
        if fn.ret != "void" and last != fn.ret:
            raise FfiError(f"{fn.name}: return type mismatch {last} != {fn.ret}")
        fn.hash_hex = hashlib.sha256(canon(fn.raw).encode("utf-8")).hexdigest()

    pairs = sorted((f.name, f.hash_hex) for f in mod.fns)
    ext_pairs = sorted((e.name, hashlib.sha256(canon(e.raw).encode("utf-8")).hexdigest()) for e in mod.externs)
    mod.merkle_root = hashlib.sha256(json.dumps({"externs": ext_pairs, "fns": pairs}).encode("utf-8")).hexdigest()


def _always_returns(e: Any) -> bool:
    if not isinstance(e, list) or not e or not isinstance(e[0], Sym):
        return False
    op = e[0].name
    if op == "ret":
        return True
    if op == "do":
        return any(_always_returns(x) for x in e[1:])
    if op == "if" and len(e) == 4:
        return _always_returns(e[2]) and _always_returns(e[3])
    return False


def _ffi_abi_ty(ty: str) -> str:
    if ty in ("u8", "bool"):
        return f"zeroext {LLVM_TY[ty]}"
    return LLVM_TY[ty]


def emit_llvm_ir(mod: FfiModule) -> str:
    globals_ir: list[str] = [
        '@.fmt_i64 = private unnamed_addr constant [6 x i8] c"%lld\\0A\\00"',
        'declare ptr @calloc(i64, i64)',
        'declare void @free(ptr)',
        'declare i32 @printf(ptr, ...)',
    ]
    extern_map = {e.name: e for e in mod.externs}
    fn_map = {f.name: f for f in mod.fns}
    for e in mod.externs:
        pts = ", ".join(_ffi_abi_ty(t) for _, t in e.params)
        globals_ir.append(f"declare {_ffi_abi_ty(e.ret)} @{e.c_sym}({pts})")

    str_counter = 0

    def intern_str(s: str) -> str:
        nonlocal str_counter
        raw = s.encode("utf-8") + b"\x00"
        esc = "".join(chr(b) if 32 <= b <= 126 and chr(b) not in '\\"' else f"\\{b:02X}" for b in raw)
        gname = f"@.str.{str_counter}"
        str_counter += 1
        globals_ir.append(f'{gname} = private unnamed_addr constant [{len(raw)} x i8] c"{esc}"')
        return gname

    fn_irs: list[str] = []
    for fn in mod.fns:
        tmp = 0
        lbl = 0
        allocas: list[str] = []
        body_lines: list[str] = []
        terminated = False

        def nt() -> str:
            nonlocal tmp
            tmp += 1
            return f"%t{tmp}"

        def nl(pfx: str) -> str:
            nonlocal lbl
            lbl += 1
            return f"{pfx}_{lbl}"

        env: dict[str, tuple[str, str]] = {}
        p_sig = ", ".join(f"{LLVM_TY[t]} %arg_{p}" for p, t in fn.params)
        for p, t in fn.params:
            slot = f"%p_{p}"
            allocas.append(f"  {slot} = alloca {LLVM_TY[t]}")
            body_lines.append(f"  store {LLVM_TY[t]} %arg_{p}, ptr {slot}")
            env[p] = (slot, t)

        def emit_e(e: Any, sc: dict[str, tuple[str, str]]) -> tuple[str, str]:
            nonlocal terminated
            if terminated:
                return "", "void"
            if isinstance(e, bool):
                return ("1" if e else "0"), "bool"
            if isinstance(e, int):
                return str(e), "i64"
            if isinstance(e, StrLit):
                return intern_str(e.value), "cstr"
            if isinstance(e, Sym):
                slot, ty = sc[e.name]
                r = nt()
                body_lines.append(f"  {r} = load {LLVM_TY[ty]}, ptr {slot}")
                return r, ty
            op = e[0].name
            args = e[1:]
            if op in ("let", "mut"):
                v, ty = emit_e(args[1], sc)
                if terminated:
                    return "", "void"
                slot = nt()
                allocas.append(f"  {slot} = alloca {LLVM_TY[ty]}")
                body_lines.append(f"  store {LLVM_TY[ty]} {v}, ptr {slot}")
                sc[args[0].name] = (slot, ty)
                return "", "void"
            if op == "set":
                v, ty = emit_e(args[1], sc)
                if terminated:
                    return "", "void"
                slot, _ = sc[args[0].name]
                body_lines.append(f"  store {LLVM_TY[ty]} {v}, ptr {slot}")
                return "", "void"
            if op in ("+", "-", "*", "/", "%"):
                a, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                b, _ = emit_e(args[1], sc)
                if terminated:
                    return "", "void"
                r = nt()
                iop = {"+": "add", "-": "sub", "*": "mul", "/": "sdiv", "%": "srem"}[op]
                body_lines.append(f"  {r} = {iop} i64 {a}, {b}")
                return r, "i64"
            if op in ("<", "<=", ">", ">=", "==", "!="):
                a, ty = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                b, _ = emit_e(args[1], sc)
                if terminated:
                    return "", "void"
                r = nt()
                if ty == "u8":
                    pred = {"<": "ult", "<=": "ule", ">": "ugt", ">=": "uge", "==": "eq", "!=": "ne"}[op]
                else:
                    pred = {"<": "slt", "<=": "sle", ">": "sgt", ">=": "sge", "==": "eq", "!=": "ne"}[op]
                body_lines.append(f"  {r} = icmp {pred} {LLVM_TY[ty]} {a}, {b}")
                return r, "bool"
            if op in ("&&", "||"):
                a, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                slot = nt()
                allocas.append(f"  {slot} = alloca i1")
                body_lines.append(f"  store i1 {a}, ptr {slot}")
                lrhs, lend = nl("lrhs"), nl("lend")
                if op == "&&":
                    body_lines.append(f"  br i1 {a}, label %{lrhs}, label %{lend}")
                else:
                    body_lines.append(f"  br i1 {a}, label %{lend}, label %{lrhs}")
                body_lines.append(f"{lrhs}:")
                terminated = False
                b, _ = emit_e(args[1], sc)
                if not terminated:
                    body_lines.append(f"  store i1 {b}, ptr {slot}")
                    body_lines.append(f"  br label %{lend}")
                body_lines.append(f"{lend}:")
                terminated = False
                r = nt()
                body_lines.append(f"  {r} = load i1, ptr {slot}")
                return r, "bool"
            if op == "if":
                c, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                lt, le, lm = nl("then"), nl("else"), nl("merge")
                body_lines.append(f"  br i1 {c}, label %{lt}, label %{le if len(args) == 3 else lm}")
                body_lines.append(f"{lt}:")
                terminated = False
                tv, tt = emit_e(args[1], dict(sc))
                t_term = terminated
                res_slot = None
                res_ty = "void"
                if len(args) == 3 and not t_term and tt != "void":
                    res_slot = nt()
                    res_ty = tt
                    allocas.append(f"  {res_slot} = alloca {LLVM_TY[tt]}")
                    body_lines.append(f"  store {LLVM_TY[tt]} {tv}, ptr {res_slot}")
                if not t_term:
                    body_lines.append(f"  br label %{lm}")
                e_term = False
                et = "void"
                if len(args) == 3:
                    body_lines.append(f"{le}:")
                    terminated = False
                    ev, et = emit_e(args[2], dict(sc))
                    e_term = terminated
                    if not e_term and et != "void":
                        if res_slot is None and t_term:
                            res_slot = nt()
                            res_ty = et
                            allocas.append(f"  {res_slot} = alloca {LLVM_TY[et]}")
                        if res_slot is not None and et == res_ty:
                            body_lines.append(f"  store {LLVM_TY[et]} {ev}, ptr {res_slot}")
                        elif res_slot is not None:
                            res_slot = None
                            res_ty = "void"
                    elif not e_term and res_slot is not None:
                        res_slot = None
                        res_ty = "void"
                    if not e_term:
                        body_lines.append(f"  br label %{lm}")
                if t_term and e_term:
                    terminated = True
                    return "", "void"
                body_lines.append(f"{lm}:")
                terminated = False
                if res_slot is not None:
                    r = nt()
                    body_lines.append(f"  {r} = load {LLVM_TY[res_ty]}, ptr {res_slot}")
                    return r, res_ty
                return "", "void"
            if op == "while":
                lc, lb, le = nl("wcond"), nl("wbody"), nl("wend")
                body_lines.append(f"  br label %{lc}")
                body_lines.append(f"{lc}:")
                terminated = False
                c, _ = emit_e(args[0], sc)
                if not terminated:
                    body_lines.append(f"  br i1 {c}, label %{lb}, label %{le}")
                body_lines.append(f"{lb}:")
                terminated = False
                wsc = dict(sc)
                for b in args[1:]:
                    emit_e(b, wsc)
                    if terminated:
                        break
                if not terminated:
                    body_lines.append(f"  br label %{lc}")
                body_lines.append(f"{le}:")
                terminated = False
                return "", "void"
            if op == "do":
                dsc = dict(sc)
                rv, rt = "", "void"
                for b in args:
                    rv, rt = emit_e(b, dsc)
                    if terminated:
                        break
                return rv, rt
            if op == "ret":
                v, ty = emit_e(args[0], sc)
                if not terminated:
                    body_lines.append(f"  ret {LLVM_TY[ty]} {v}")
                    terminated = True
                return "", "void"
            if op == "new_u8":
                n, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                r = nt()
                body_lines.append(f"  {r} = call ptr @calloc(i64 {n}, i64 1)")
                return r, "buf_u8"
            if op == "free":
                p, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                body_lines.append(f"  call void @free(ptr {p})")
                return "", "void"
            if op == "print_i64":
                v, _ = emit_e(args[0], sc)
                if terminated:
                    return "", "void"
                body_lines.append(f"  call i32 (ptr, ...) @printf(ptr @.fmt_i64, i64 {v})")
                return "", "void"
            if op in extern_map:
                ex = extern_map[op]
                evals = []
                for a, (_, t) in zip(args, ex.params):
                    av, _ = emit_e(a, sc)
                    if terminated:
                        return "", "void"
                    evals.append(f"{_ffi_abi_ty(t)} {av}")
                if ex.ret == "void":
                    body_lines.append(f"  call void @{ex.c_sym}({', '.join(evals)})")
                    return "", "void"
                r = nt()
                body_lines.append(f"  {r} = call {_ffi_abi_ty(ex.ret)} @{ex.c_sym}({', '.join(evals)})")
                return r, ex.ret
            if op in fn_map:
                cf = fn_map[op]
                evals = []
                for a, (_, t) in zip(args, cf.params):
                    av, _ = emit_e(a, sc)
                    if terminated:
                        return "", "void"
                    evals.append(f"{LLVM_TY[t]} {av}")
                if cf.ret == "void":
                    body_lines.append(f"  call void @krn_{cf.name}({', '.join(evals)})")
                    return "", "void"
                r = nt()
                body_lines.append(f"  {r} = call {LLVM_TY[cf.ret]} @krn_{cf.name}({', '.join(evals)})")
                return r, cf.ret
            raise FfiError(f"Cannot emit {op}")

        last_v, last_t = "", "void"
        for b in fn.body:
            last_v, last_t = emit_e(b, env)
        if not terminated:
            if fn.ret == "void":
                body_lines.append("  ret void")
            else:
                body_lines.append(f"  ret {LLVM_TY[fn.ret]} {last_v}")

        linkage = "internal " if fn.name != "main" else ""
        fn_irs.append(
            f"define {linkage}{LLVM_TY[fn.ret]} @krn_{fn.name}({p_sig}) {{\nentry:\n"
            + "\n".join(allocas + body_lines)
            + "\n}"
        )

    fn_irs.append(
        "define i32 @main() {\nentry:\n  %r = call i64 @krn_main()\n  %c = trunc i64 %r to i32\n  ret i32 %c\n}"
    )
    return "\n\n".join(globals_ir + fn_irs) + "\n"


def read_idx_only_seek(path: Path) -> dict[str, Any]:
    with path.open("rb", buffering=0) as f:
        fd = f.fileno()
        ehdr = os.pread(fd, 64, 0)
        e_shoff = struct.unpack_from("<Q", ehdr, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", ehdr, 58)
        sht = os.pread(fd, e_shentsize * e_shnum, e_shoff)
        hdrs = [struct.unpack_from("<IIQQQQ", sht, i * e_shentsize) for i in range(e_shnum)]
        _, _, _, _, soff, ssz = hdrs[e_shstrndx]
        strtab = os.pread(fd, ssz, soff)
        for sh_name, _, _, _, off, sz in hdrs:
            end = strtab.find(b"\x00", sh_name)
            if strtab[sh_name:end].decode("utf-8", errors="replace") == ".karyon.idx":
                return json.loads(os.pread(fd, sz, off).decode("utf-8"))
    raise FfiError("No .karyon.idx found")


def cmd_build(args: argparse.Namespace) -> None:
    src = Path(args.file).read_text(encoding="utf-8")
    mod = parse_module(src)
    check_and_hash(mod)
    ir = emit_llvm_ir(mod)

    slices: list[bytes] = []
    fn_idx = []
    offset = 0
    for fn in mod.fns:
        comp = zstd.compress(canon(fn.raw).encode("utf-8"), level=12)
        slices.append(comp)
        fn_idx.append({
            "name": fn.name, "hash": fn.hash_hex, "params": fn.params, "ret": fn.ret,
            "effects": fn.effects, "pre": [canon(p) for p in fn.pres], "post": [canon(p) for p in fn.posts],
            "ast_offset": offset, "ast_zstd_len": len(comp),
        })
        offset += len(comp)

    idx_obj = {
        "module": mod.name,
        "merkle_root": mod.merkle_root,
        "linked_libs": args.libs,
        "externs": [
            {"name": e.name, "c_sym": e.c_sym, "params": e.params, "ret": e.ret, "effects": e.effects}
            for e in mod.externs
        ],
        "functions": fn_idx,
    }
    ast_blob = b"".join(slices)

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        ll = td_p / "mod.ll"
        ll.write_text(ir, encoding="utf-8")
        out_path = Path(args.output)
        cmd = ["clang", "-O3", "-Wno-override-module", str(ll), "-o", str(out_path)]
        for lp in args.lib_paths:
            cmd += [f"-L{lp}", f"-Wl,-rpath,{os.path.abspath(lp)}"]
        for lib in args.libs:
            cmd.append(f"-l{lib}")
        subprocess.run(cmd, check=True)

        prov = {
            "module": mod.name,
            "merkle_root": mod.merkle_root,
            "linked_libs": args.libs,
            "ast_zstd_bytes": len(ast_blob),
        }
        (td_p / "idx").write_bytes(json.dumps(idx_obj).encode("utf-8"))
        (td_p / "ast").write_bytes(ast_blob)
        (td_p / "prov").write_bytes(json.dumps(prov).encode("utf-8"))
        subprocess.run([
            "objcopy",
            "--add-section", f".karyon.idx={td_p / 'idx'}", "--set-section-flags", ".karyon.idx=contents,readonly",
            "--add-section", f".karyon.ast={td_p / 'ast'}", "--set-section-flags", ".karyon.ast=contents,readonly",
            "--add-section", f".karyon.prov={td_p / 'prov'}", "--set-section-flags", ".karyon.prov=contents,readonly",
            str(out_path),
        ], check=True)

    print(json.dumps({"ok": True, "output": str(out_path), "merkle_root": mod.merkle_root, "linked_libs": args.libs, "ast_zstd_bytes": len(ast_blob)}, indent=2))


def cmd_inspect(args: argparse.Namespace) -> None:
    idx = read_idx_only_seek(Path(args.binary))
    libs = " ".join(f"-l{l}" for l in idx["linked_libs"])
    lines = [f"(idx {idx['module']} #{idx['merkle_root'][:12]} (libs {libs})"]
    for e in idx["externs"]:
        ps = " ".join(f"({p} {t})" for p, t in e["params"])
        ef = " ".join(e["effects"])
        lines.append(f'  (extern {e["name"]} ({ps}) {e["ret"]} ({ef}) "{e["c_sym"]}")')
    for f in idx["functions"]:
        ps = " ".join(f"({p} {t})" for p, t in f["params"])
        ef = " ".join(f["effects"])
        ct = " ".join([f"(pre {x})" for x in f["pre"]] + [f"(post {x})" for x in f["post"]])
        ct_s = f" {ct}" if ct else ""
        lines.append(f"  (sig {f['name']} ({ps}) {f['ret']} ({ef}){ct_s} #{f['hash'][:8]})")
    lines[-1] += ")"
    print("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(prog="karyon_ffi")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("file")
    b.add_argument("-o", "--output", required=True)
    b.add_argument("-L", dest="lib_paths", action="append", default=[])
    b.add_argument("-l", dest="libs", action="append", default=[])
    i = sub.add_parser("inspect")
    i.add_argument("binary")
    ns = ap.parse_args()
    if ns.cmd == "build":
        cmd_build(ns)
    else:
        cmd_inspect(ns)


if __name__ == "__main__":
    main()
