#!/usr/bin/env python3
"""
Karyon — Canonical S-Expression Systems Language & Self-Carrying ELF64 Toolchain.

Commands:
  karyon.py check   <file.krn>                          Type/effect/contract check (JSON output)
  karyon.py build   <file.krn> -o <out> [--tier fast|release] [--no-embed] [--snapshot-uri URI] [--no-fma]
  karyon.py inspect <binary>                            Chromatin-folded view (seeks & reads ONLY .karyon.idx + .karyon.prov)
  karyon.py unfold  <binary> <fn-or-hash>               Lazily seeks & decompresses a single function slice from .karyon.ast
  karyon.py view    <binary|file.krn> [--fn NAME]       Project canonical source to human-readable pseudocode
  karyon.py patch   <binary> <fn-or-hash> <fn.krn> -o <out> [--tier fast|release]
                                                        Offline binary-to-binary rebuild via embedded source
  karyon.py verify  <binary>                            Verify SHF_ALLOC section digest, non-ALLOC flags, idx & AST hashes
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

COMPILER_VERSION = "karyon-proto"
FORMAT_VERSION = "2.1"
LEGACY_FORMAT_VERSIONS = {"2.0"}

VALID_TYPES = {"i64", "f64", "u8", "bool", "void", "buf_u8", "buf_f64"}
VALID_EFFECTS = {"alloc", "io", "write"}
BIN_ARITH = {"+", "-", "*", "/", "%"}
BIN_CMP = {"<", "<=", ">", ">=", "==", "!="}
BIN_LOGIC = {"&&", "||"}
UNARY_OPS = {"!", "neg", "i2f", "f2i", "i2u8", "u82i"}
RESERVED_WORDS = {
    "mod", "fn", "pre", "post", "let", "mut", "set", "if", "while", "for", "do", "ret",
    "true", "false", "res", "new_u8", "new_f64", "free", "get", "put", "print_i64", "print_f64",
    *VALID_TYPES, *VALID_EFFECTS, *UNARY_OPS,
}
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

@dataclass
class Diagnostic:
    code: str
    message: str
    fn: str = "<module>"
    node: str = ""
    expected: str = ""
    actual: str = ""

    def to_dict(self) -> dict[str, str]:
        d = {"code": self.code, "fn": self.fn, "message": self.message}
        if self.node:
            d["node"] = self.node
        if self.expected:
            d["expected"] = self.expected
        if self.actual:
            d["actual"] = self.actual
        return d


class KaryonError(Exception):
    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__(json.dumps({"ok": False, "errors": [d.to_dict() for d in diagnostics]}, indent=2))


# ---------------------------------------------------------------------------
# Tokenizer & S-Expression Parser
# ---------------------------------------------------------------------------

@dataclass
class IntLit:
    value: int

@dataclass
class FloatLit:
    value: float

@dataclass
class BoolLit:
    value: bool

@dataclass
class Sym:
    name: str

SExpr = IntLit | FloatLit | BoolLit | Sym | list["SExpr"]

TOKEN_RE = re.compile(
    r"""
    (?:
        (;[^\n]*) |                                               # comment
        (\() |                                                    # lparen
        (\)) |                                                    # rparen
        (-?(?:\d+\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)(?=$|[\s();])) |  # float (incl. 1e-05)
        (-?\d+(?=$|[\s();])) |                                    # int
        ([^\s();]+)                                               # symbol
    )
    """,
    re.VERBOSE,
)


def tokenize(src: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    n = len(src)
    while pos < n:
        while pos < n and src[pos].isspace():
            pos += 1
        if pos >= n:
            break
        m = TOKEN_RE.match(src, pos)
        if not m:
            raise KaryonError([Diagnostic("E_LEX", f"Unexpected character at offset {pos}: {src[pos:pos+16]!r}")])
        pos = m.end()
        comment, lp, rp, flt, integer, sym = m.groups()
        if comment is not None:
            continue
        if lp:
            tokens.append(("(", "("))
        elif rp:
            tokens.append((")", ")"))
        elif flt is not None:
            tokens.append(("FLOAT", flt))
        elif integer is not None:
            tokens.append(("INT", integer))
        elif sym is not None:
            tokens.append(("SYM", sym))
    return tokens


def parse_sexpr(src: str) -> list[SExpr]:
    tokens = tokenize(src)
    idx = 0
    n = len(tokens)

    def read_one() -> SExpr:
        nonlocal idx
        if idx >= n:
            raise KaryonError([Diagnostic("E_PARSE", "Unexpected end of input")])
        kind, val = tokens[idx]
        idx += 1
        if kind == "(":
            items: list[SExpr] = []
            while idx < n and tokens[idx][0] != ")":
                items.append(read_one())
            if idx >= n:
                raise KaryonError([Diagnostic("E_PARSE", "Unclosed '('")])
            idx += 1
            return items
        if kind == ")":
            raise KaryonError([Diagnostic("E_PARSE", "Unexpected ')'")])
        if kind == "INT":
            ival = int(val)
            if ival < -(1 << 63) or ival > (1 << 63) - 1:
                raise KaryonError([Diagnostic("E_LEX", f"Integer literal out of signed 64-bit range: {val}")])
            return IntLit(ival)
        if kind == "FLOAT":
            fval = float(val)
            if not math.isfinite(fval):
                raise KaryonError([Diagnostic("E_LEX", f"Non-finite floating-point literal: {val}")])
            return FloatLit(fval)
        if val == "true":
            return BoolLit(True)
        if val == "false":
            return BoolLit(False)
        return Sym(val)

    forms: list[SExpr] = []
    while idx < n:
        forms.append(read_one())
    return forms


def format_float_canonical(val: float) -> str:
    s = repr(val)
    if "." not in s and "e" not in s and "E" not in s:
        s += ".0"
    return s


def sexpr_to_canonical(expr: SExpr) -> str:
    if isinstance(expr, IntLit):
        return str(expr.value)
    if isinstance(expr, FloatLit):
        return format_float_canonical(expr.value)
    if isinstance(expr, BoolLit):
        return "true" if expr.value else "false"
    if isinstance(expr, Sym):
        return expr.name
    return "(" + " ".join(sexpr_to_canonical(x) for x in expr) + ")"


def validate_ident(name: str, kind: str, fn: str = "<module>") -> None:
    if not IDENT_RE.match(name) or name in RESERVED_WORDS:
        raise KaryonError([Diagnostic("E_NAME", f"Invalid or reserved {kind} identifier '{name}'", fn=fn, node=name)])


# ---------------------------------------------------------------------------
# Parsed Module & Function Structures
# ---------------------------------------------------------------------------

@dataclass
class FnDef:
    name: str
    params: list[tuple[str, str]]
    ret_type: str
    effects: list[str]
    pres: list[SExpr]
    posts: list[SExpr]
    body: list[SExpr]
    raw_sexpr: SExpr
    content_hash: str = ""
    expr_types: dict[int, str] = field(default_factory=dict)

    def canonical_source(self) -> str:
        return sexpr_to_canonical(self.raw_sexpr)

    def interface_dict(self, ast_offset: int | None = None, ast_zstd_len: int | None = None) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "hash": self.content_hash,
            "params": [[p, t] for p, t in self.params],
            "ret": self.ret_type,
            "effects": sorted(self.effects),
            "pre": [sexpr_to_canonical(p) for p in self.pres],
            "post": [sexpr_to_canonical(p) for p in self.posts],
        }
        if ast_offset is not None and ast_zstd_len is not None:
            d["ast_offset"] = ast_offset
            d["ast_zstd_len"] = ast_zstd_len
        return d


@dataclass
class Module:
    name: str
    fns: list[FnDef]
    fn_map: dict[str, FnDef] = field(default_factory=dict)
    merkle_root: str = ""

    def canonical_source(self) -> str:
        parts = [f"(mod {self.name}"] + [fn.canonical_source() for fn in self.fns]
        return " ".join(parts) + ")"


def parse_fn_def(form: SExpr) -> FnDef:
    if not isinstance(form, list) or len(form) < 6 or not isinstance(form[0], Sym) or form[0].name != "fn":
        raise KaryonError([Diagnostic("E_PARSE", "Expected (fn <name> (<params>) <ret> (<effects>) <body...>)", node=sexpr_to_canonical(form))])
    if not isinstance(form[1], Sym):
        raise KaryonError([Diagnostic("E_PARSE", "Function name must be a symbol", node=sexpr_to_canonical(form))])
    fname = form[1].name
    validate_ident(fname, "function", fn=fname)

    if not isinstance(form[2], list):
        raise KaryonError([Diagnostic("E_PARSE", "Parameter list must be a list", fn=fname)])
    params: list[tuple[str, str]] = []
    seen_p: set[str] = set()
    for p in form[2]:
        if not isinstance(p, list) or len(p) != 2 or not isinstance(p[0], Sym) or not isinstance(p[1], Sym):
            raise KaryonError([Diagnostic("E_PARSE", "Each param must be (<name> <type>)", fn=fname, node=sexpr_to_canonical(p))])
        pname, ptype = p[0].name, p[1].name
        validate_ident(pname, "parameter", fn=fname)
        if ptype not in VALID_TYPES or ptype == "void":
            raise KaryonError([Diagnostic("E_TYPE", f"Invalid parameter type '{ptype}'", fn=fname, node=pname)])
        if pname in seen_p:
            raise KaryonError([Diagnostic("E_NAME", f"Duplicate parameter '{pname}'", fn=fname)])
        seen_p.add(pname)
        params.append((pname, ptype))

    if not isinstance(form[3], Sym) or form[3].name not in VALID_TYPES:
        raise KaryonError([Diagnostic("E_TYPE", f"Invalid return type: {sexpr_to_canonical(form[3])}", fn=fname)])
    ret_type = form[3].name

    if fname == "main":
        if params:
            raise KaryonError([Diagnostic("E_TYPE", "Entrypoint 'main' must take 0 parameters", fn=fname)])
        if ret_type not in ("i64", "void"):
            raise KaryonError([Diagnostic("E_TYPE", "Entrypoint 'main' must return i64 or void", fn=fname, expected="i64|void", actual=ret_type)])

    if not isinstance(form[4], list):
        raise KaryonError([Diagnostic("E_EFFECT", "Effect set must be a list e.g. () or (alloc io write)", fn=fname)])
    effects: list[str] = []
    for ef in form[4]:
        if not isinstance(ef, Sym) or ef.name not in VALID_EFFECTS:
            raise KaryonError([Diagnostic("E_EFFECT", f"Unknown effect '{sexpr_to_canonical(ef)}'", fn=fname, expected="alloc | io | write")])
        if ef.name not in effects:
            effects.append(ef.name)
    effects.sort()

    # Enforce header-only contracts before body expressions
    pres: list[SExpr] = []
    posts: list[SExpr] = []
    body: list[SExpr] = []
    in_body = False
    for item in form[5:]:
        is_contract = isinstance(item, list) and len(item) == 2 and isinstance(item[0], Sym) and item[0].name in ("pre", "post")
        if is_contract:
            if in_body:
                raise KaryonError([Diagnostic("E_PARSE", "Contracts (pre/post) must appear before body expressions", fn=fname, node=sexpr_to_canonical(item))])
            if item[0].name == "pre":
                pres.append(item[1])
            else:
                posts.append(item[1])
        else:
            in_body = True
            body.append(item)

    if not body:
        raise KaryonError([Diagnostic("E_PARSE", "Function body cannot be empty", fn=fname)])

    return FnDef(fname, params, ret_type, effects, pres, posts, body, form)


def parse_module(src: str) -> Module:
    forms = parse_sexpr(src)
    if len(forms) != 1 or not isinstance(forms[0], list) or len(forms[0]) < 3:
        raise KaryonError([Diagnostic("E_PARSE", "Expected a single (mod <name> <fn...>) top-level form")])
    mod_form = forms[0]
    if not isinstance(mod_form[0], Sym) or mod_form[0].name != "mod" or not isinstance(mod_form[1], Sym):
        raise KaryonError([Diagnostic("E_PARSE", "Top-level form must start with (mod <name> ...)")])
    mod_name = mod_form[1].name
    validate_ident(mod_name, "module")
    fns: list[FnDef] = []
    fn_map: dict[str, FnDef] = {}
    for f in mod_form[2:]:
        fn = parse_fn_def(f)
        if fn.name in fn_map:
            raise KaryonError([Diagnostic("E_NAME", f"Duplicate function '{fn.name}'", fn=fn.name)])
        fns.append(fn)
        fn_map[fn.name] = fn
    return Module(mod_name, fns, fn_map)


# ---------------------------------------------------------------------------
# Alpha-Normalized Content Hashing with Tarjan SCC Cycle Hashing (Full SHA-256)
# ---------------------------------------------------------------------------

def normalize_fn_for_hash(
    fn: FnDef,
    fn_hashes: dict[str, str],
    all_fn_names: set[str],
    scc_slots: dict[str, str] | None = None,
) -> str:
    """
    Canonicalize a function by replacing all parameter/local bindings with
    lexically scoped positional slots ($0, $1, ...) and replacing callee names
    with their full SHA-256 content hashes (or canonical SCC slots for cycles).
    Invariant to formatting, comments, and capture-avoiding local alpha-renaming.
    """
    counter = 0
    env_stack: list[dict[str, str]] = [{}]

    def bind(name: str) -> str:
        nonlocal counter
        slot = f"${counter}"
        counter += 1
        env_stack[-1][name] = slot
        return slot

    def lookup(name: str) -> str | None:
        for scope in reversed(env_stack):
            if name in scope:
                return scope[name]
        return None

    param_strs = []
    for pname, ptype in fn.params:
        slot = bind(pname)
        param_strs.append(f"({slot} {ptype})")

    def norm_expr(e: SExpr, allow_res: bool = False) -> str:
        if isinstance(e, IntLit):
            return str(e.value)
        if isinstance(e, FloatLit):
            return format_float_canonical(e.value)
        if isinstance(e, BoolLit):
            return "true" if e.value else "false"
        if isinstance(e, Sym):
            if allow_res and e.name == "res":
                return "$res"
            slot = lookup(e.name)
            return slot if slot is not None else e.name
        if not e:
            return "()"
        head = e[0]
        if not isinstance(head, Sym):
            return "(" + " ".join(norm_expr(x, allow_res) for x in e) + ")"
        op = head.name
        if op in ("let", "mut"):
            if len(e) == 3 and isinstance(e[1], Sym):
                rhs = norm_expr(e[2], allow_res)
                slot = bind(e[1].name)
                return f"({op} {slot} {rhs})"
            if len(e) == 4 and isinstance(e[1], Sym) and isinstance(e[2], Sym):
                rhs = norm_expr(e[3], allow_res)
                slot = bind(e[1].name)
                return f"({op} {slot} {e[2].name} {rhs})"
        if op == "if" and len(e) in (3, 4):
            c_s = norm_expr(e[1], allow_res)
            env_stack.append({})
            t_s = norm_expr(e[2], allow_res)
            env_stack.pop()
            if len(e) == 4:
                env_stack.append({})
                f_s = norm_expr(e[3], allow_res)
                env_stack.pop()
                return f"(if {c_s} {t_s} {f_s})"
            return f"(if {c_s} {t_s})"
        if op == "while" and len(e) >= 3:
            c_s = norm_expr(e[1], allow_res)
            env_stack.append({})
            b_s = " ".join(norm_expr(b, allow_res) for b in e[2:])
            env_stack.pop()
            return f"(while {c_s} {b_s})"
        if op == "for" and len(e) >= 3 and isinstance(e[1], list) and len(e[1]) in (3, 4) and isinstance(e[1][0], Sym):
            hdr = e[1]
            start_s = norm_expr(hdr[1], allow_res)
            end_s = norm_expr(hdr[2], allow_res)
            step_s = (" " + norm_expr(hdr[3], allow_res)) if len(hdr) == 4 else ""
            env_stack.append({})
            slot = bind(hdr[0].name)
            body_s = " ".join(norm_expr(b, allow_res) for b in e[2:])
            env_stack.pop()
            return f"(for ({slot} {start_s} {end_s}{step_s}) {body_s})"
        if op == "do":
            env_stack.append({})
            body_s = " ".join(norm_expr(b, allow_res) for b in e[1:])
            env_stack.pop()
            return f"(do {body_s})"
        if op in all_fn_names:
            if scc_slots and op in scc_slots:
                callee = scc_slots[op]
            elif op == fn.name:
                callee = "#self"
            else:
                callee = f"#{fn_hashes[op]}"
            args_s = " ".join(norm_expr(a, allow_res) for a in e[1:])
            return f"({callee} {args_s})" if args_s else f"({callee})"
        args_s = " ".join(norm_expr(a, allow_res) for a in e[1:])
        return f"({op} {args_s})" if args_s else f"({op})"

    pre_strs = [f"(pre {norm_expr(p)})" for p in fn.pres]
    post_strs = [f"(post {norm_expr(p, allow_res=True)})" for p in fn.posts]
    body_strs = [norm_expr(b) for b in fn.body]
    eff_str = "(" + " ".join(sorted(fn.effects)) + ")"
    parts = [f"(fn ({' '.join(param_strs)}) {fn.ret_type} {eff_str}"] + pre_strs + post_strs + body_strs
    return " ".join(parts) + ")"


def tarjan_sccs(nodes: list[str], deps: dict[str, set[str]]) -> list[list[str]]:
    """Return SCCs in reverse topological order (callees before callers)."""
    index_counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlinks: dict[str, int] = {}
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        nonlocal index_counter
        indices[v] = index_counter
        lowlinks[v] = index_counter
        index_counter += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(deps[v]):
            if w not in indices:
                strongconnect(w)
                lowlinks[v] = min(lowlinks[v], lowlinks[w])
            elif w in on_stack:
                lowlinks[v] = min(lowlinks[v], indices[w])
        if lowlinks[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(sorted(comp))

    for n in sorted(nodes):
        if n not in indices:
            strongconnect(n)
    return sccs


def compute_content_hashes(mod: Module) -> None:
    all_names = set(mod.fn_map.keys())
    deps: dict[str, set[str]] = {fn.name: set() for fn in mod.fns}

    def scan(e: SExpr, out: set[str]) -> None:
        if isinstance(e, list) and e:
            if isinstance(e[0], Sym):
                op = e[0].name
                if op == "for" and len(e) >= 2 and isinstance(e[1], list):
                    # Scan loop start, end, optional step, and body — NEVER the binder e[1][0]
                    for item in e[1][1:]:
                        scan(item, out)
                    for item in e[2:]:
                        scan(item, out)
                    return
                if op in ("let", "mut", "set"):
                    rhs = e[-1]
                    scan(rhs, out)
                    return
                if op in all_names:
                    out.add(op)
            for item in e[1:]:
                scan(item, out)

    for fn in mod.fns:
        for expr in fn.pres + fn.posts + fn.body:
            scan(expr, deps[fn.name])
        deps[fn.name].discard(fn.name)

    sccs = tarjan_sccs(list(all_names), deps)
    fn_hashes: dict[str, str] = {}

    for comp in sccs:
        if len(comp) == 1:
            name = comp[0]
            fn = mod.fn_map[name]
            norm = normalize_fn_for_hash(fn, fn_hashes, all_names)
            h = hashlib.sha256(norm.encode("utf-8")).hexdigest()
            fn.content_hash = h
            fn_hashes[name] = h
        else:
            # Mutually recursive SCC: canonicalize the entire cycle as a single unit!
            # Order members canonically by their structure-only pre-hash (breaking ties by name).
            pre_slots = {m: "#cycle" for m in comp}
            ordered = sorted(
                comp,
                key=lambda m: (
                    hashlib.sha256(normalize_fn_for_hash(mod.fn_map[m], fn_hashes, all_names, pre_slots).encode("utf-8")).hexdigest(),
                    m,
                ),
            )
            scc_slots = {m: f"#scc{i}" for i, m in enumerate(ordered)}
            cycle_norm = "(scc " + " ".join(
                normalize_fn_for_hash(mod.fn_map[m], fn_hashes, all_names, scc_slots) for m in ordered
            ) + ")"
            cycle_hash = hashlib.sha256(cycle_norm.encode("utf-8")).hexdigest()
            for i, m in enumerate(ordered):
                h = hashlib.sha256(f"{cycle_hash}:{i}".encode("utf-8")).hexdigest()
                mod.fn_map[m].content_hash = h
                fn_hashes[m] = h

    merkle_payload = "\n".join(f"{fn.name}:{fn.content_hash}" for fn in sorted(mod.fns, key=lambda f: f.name))
    mod.merkle_root = hashlib.sha256(merkle_payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Static Type, Effect & Contract Checker
# ---------------------------------------------------------------------------

def expr_always_returns(e: SExpr) -> bool:
    if not isinstance(e, list) or not e or not isinstance(e[0], Sym):
        return False
    op = e[0].name
    if op == "ret":
        return True
    if op == "if" and len(e) == 4:
        return expr_always_returns(e[2]) and expr_always_returns(e[3])
    if op == "do":
        return any(expr_always_returns(x) for x in e[1:])
    return False


def check_module(mod: Module) -> None:
    errors: list[Diagnostic] = []

    for fn in mod.fns:
        allowed_effects = set(fn.effects)
        scopes: list[dict[str, tuple[str, bool]]] = [{}]
        for pname, ptype in fn.params:
            scopes[0][pname] = (ptype, False)

        def lookup(name: str) -> tuple[str, bool] | None:
            for sc in reversed(scopes):
                if name in sc:
                    return sc[name]
            return None

        def require_effect(eff: str, node: SExpr, in_contract: bool) -> None:
            if in_contract:
                errors.append(Diagnostic("E_CONTRACT_EFFECT", f"Contracts must be pure; '{eff}' effect forbidden", fn=fn.name, node=sexpr_to_canonical(node), expected="pure", actual=eff))
            elif eff not in allowed_effects:
                errors.append(Diagnostic("E_EFFECT", f"Operation requires effect '{eff}' not declared in function signature", fn=fn.name, node=sexpr_to_canonical(node), expected=eff, actual=str(sorted(allowed_effects))))

        def check_expr(e: SExpr, in_contract: bool = False, allow_res: bool = False) -> str:
            t = _check_expr(e, in_contract, allow_res)
            fn.expr_types[id(e)] = t
            return t

        def _check_expr(e: SExpr, in_contract: bool, allow_res: bool) -> str:
            if isinstance(e, IntLit):
                return "i64"
            if isinstance(e, FloatLit):
                return "f64"
            if isinstance(e, BoolLit):
                return "bool"
            if isinstance(e, Sym):
                if allow_res and e.name == "res":
                    if fn.ret_type == "void":
                        errors.append(Diagnostic("E_CONTRACT", "Void function has no 'res' return value", fn=fn.name, node="res"))
                        return "i64"
                    return fn.ret_type
                found = lookup(e.name)
                if found is None:
                    errors.append(Diagnostic("E_UNDEF", f"Undefined variable '{e.name}'", fn=fn.name, node=e.name))
                    return "i64"
                return found[0]
            if not isinstance(e, list) or not e:
                errors.append(Diagnostic("E_PARSE", "Empty expression ()", fn=fn.name))
                return "void"
            if not isinstance(e[0], Sym):
                errors.append(Diagnostic("E_PARSE", "Call head must be an operator or function name", fn=fn.name, node=sexpr_to_canonical(e)))
                return "void"

            op = e[0].name
            args = e[1:]

            if op in ("let", "mut"):
                if in_contract:
                    errors.append(Diagnostic("E_CONTRACT", f"'{op}' not allowed inside contracts", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                if len(args) == 2 and isinstance(args[0], Sym):
                    vname = args[0].name
                    if not IDENT_RE.match(vname) or vname in RESERVED_WORDS:
                        errors.append(Diagnostic("E_NAME", f"Invalid or reserved variable name '{vname}'", fn=fn.name, node=vname))
                    vtype = check_expr(args[1])
                    if vtype == "void":
                        errors.append(Diagnostic("E_TYPE", f"Cannot bind void to '{vname}'", fn=fn.name, node=sexpr_to_canonical(e)))
                    scopes[-1][vname] = (vtype, op == "mut")
                    return "void"
                if len(args) == 3 and isinstance(args[0], Sym) and isinstance(args[1], Sym):
                    vname, ann_t = args[0].name, args[1].name
                    if not IDENT_RE.match(vname) or vname in RESERVED_WORDS:
                        errors.append(Diagnostic("E_NAME", f"Invalid or reserved variable name '{vname}'", fn=fn.name, node=vname))
                    if ann_t not in VALID_TYPES or ann_t == "void":
                        errors.append(Diagnostic("E_TYPE", f"Invalid type annotation '{ann_t}'", fn=fn.name, node=sexpr_to_canonical(e)))
                        return "void"
                    vtype = check_expr(args[2])
                    if vtype != ann_t:
                        errors.append(Diagnostic("E_TYPE", f"Binding '{vname}' type mismatch", fn=fn.name, node=sexpr_to_canonical(e), expected=ann_t, actual=vtype))
                    scopes[-1][vname] = (ann_t, op == "mut")
                    return "void"
                errors.append(Diagnostic("E_PARSE", f"Malformed '{op}' form", fn=fn.name, node=sexpr_to_canonical(e)))
                return "void"

            if op == "set":
                if in_contract:
                    errors.append(Diagnostic("E_CONTRACT", "'set' forbidden in contracts", fn=fn.name))
                    return "void"
                if len(args) != 2 or not isinstance(args[0], Sym):
                    errors.append(Diagnostic("E_PARSE", "Expected (set <var> <expr>)", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                vname = args[0].name
                found = lookup(vname)
                if found is None:
                    errors.append(Diagnostic("E_UNDEF", f"Cannot assign to undefined variable '{vname}'", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                vtype, is_mut = found
                if not is_mut:
                    errors.append(Diagnostic("E_IMMUT", f"Cannot mutate immutable binding '{vname}' (declare with 'mut')", fn=fn.name, node=sexpr_to_canonical(e)))
                rhs_t = check_expr(args[1])
                if rhs_t != vtype:
                    errors.append(Diagnostic("E_TYPE", f"Assignment to '{vname}' type mismatch", fn=fn.name, node=sexpr_to_canonical(e), expected=vtype, actual=rhs_t))
                return "void"

            if op in BIN_ARITH:
                if len(args) != 2:
                    errors.append(Diagnostic("E_ARITY", f"Operator '{op}' expects 2 arguments", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "i64"
                t1 = check_expr(args[0], in_contract, allow_res)
                t2 = check_expr(args[1], in_contract, allow_res)
                allowed_nums = ("i64",) if op == "%" else ("i64", "f64")
                if t1 not in allowed_nums or t1 != t2:
                    errors.append(Diagnostic("E_TYPE", f"Operator '{op}' requires matching {'i64' if op == '%' else 'i64/f64'} operands", fn=fn.name, node=sexpr_to_canonical(e), expected=t1 if t1 in allowed_nums else "i64|f64", actual=f"({t1}, {t2})"))
                    return t1 if t1 in allowed_nums else "i64"
                return t1

            if op in BIN_CMP:
                if len(args) != 2:
                    errors.append(Diagnostic("E_ARITY", f"Operator '{op}' expects 2 arguments", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "bool"
                t1 = check_expr(args[0], in_contract, allow_res)
                t2 = check_expr(args[1], in_contract, allow_res)
                valid_cmp = {"i64", "f64", "u8", "bool"} if op in ("==", "!=") else {"i64", "f64", "u8"}
                if t1 not in valid_cmp or t1 != t2:
                    errors.append(Diagnostic("E_TYPE", f"Comparison '{op}' type mismatch", fn=fn.name, node=sexpr_to_canonical(e), expected=t1, actual=f"({t1}, {t2})"))
                return "bool"

            if op in BIN_LOGIC:
                if len(args) != 2:
                    errors.append(Diagnostic("E_ARITY", f"Operator '{op}' expects 2 arguments", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "bool"
                t1 = check_expr(args[0], in_contract, allow_res)
                t2 = check_expr(args[1], in_contract, allow_res)
                if t1 != "bool" or t2 != "bool":
                    errors.append(Diagnostic("E_TYPE", f"Logical '{op}' requires bool operands", fn=fn.name, node=sexpr_to_canonical(e), expected="(bool, bool)", actual=f"({t1}, {t2})"))
                return "bool"

            if op in UNARY_OPS:
                if len(args) != 1:
                    errors.append(Diagnostic("E_ARITY", f"Unary '{op}' expects 1 argument", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "i64"
                t1 = check_expr(args[0], in_contract, allow_res)
                if op == "!":
                    if t1 != "bool":
                        errors.append(Diagnostic("E_TYPE", "'!' expects bool", fn=fn.name, expected="bool", actual=t1))
                    return "bool"
                if op == "neg":
                    if t1 not in ("i64", "f64"):
                        errors.append(Diagnostic("E_TYPE", "'neg' expects i64 or f64", fn=fn.name, expected="i64|f64", actual=t1))
                        return "i64"
                    return t1
                cast_map = {"i2f": ("i64", "f64"), "f2i": ("f64", "i64"), "i2u8": ("i64", "u8"), "u82i": ("u8", "i64")}
                src_t, dst_t = cast_map[op]
                if t1 != src_t:
                    errors.append(Diagnostic("E_TYPE", f"Cast '{op}' expects {src_t}", fn=fn.name, node=sexpr_to_canonical(e), expected=src_t, actual=t1))
                return dst_t

            if op == "if":
                if len(args) not in (2, 3):
                    errors.append(Diagnostic("E_ARITY", "'if' expects 2 or 3 arguments", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                ct = check_expr(args[0], in_contract, allow_res)
                if ct != "bool":
                    errors.append(Diagnostic("E_TYPE", "'if' condition must be bool", fn=fn.name, node=sexpr_to_canonical(args[0]), expected="bool", actual=ct))
                scopes.append({})
                tt = check_expr(args[1], in_contract, allow_res)
                scopes.pop()
                if len(args) == 3:
                    scopes.append({})
                    et = check_expr(args[2], in_contract, allow_res)
                    scopes.pop()
                    t_ret = expr_always_returns(args[1])
                    e_ret = expr_always_returns(args[2])
                    if t_ret and e_ret:
                        return "void"
                    if t_ret:
                        return et
                    if e_ret:
                        return tt
                    if tt != et:
                        errors.append(Diagnostic("E_TYPE", "'if' branch types differ", fn=fn.name, node=sexpr_to_canonical(e), expected=tt, actual=et))
                        return tt
                    return tt
                if tt != "void" and not expr_always_returns(args[1]):
                    errors.append(Diagnostic("E_TYPE", "Single-branch 'if' body must have type void", fn=fn.name, node=sexpr_to_canonical(e), expected="void", actual=tt))
                return "void"

            if op == "while":
                if in_contract or len(args) < 2:
                    errors.append(Diagnostic("E_PARSE", "Invalid 'while' form", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                ct = check_expr(args[0])
                if ct != "bool":
                    errors.append(Diagnostic("E_TYPE", "'while' condition must be bool", fn=fn.name, expected="bool", actual=ct))
                scopes.append({})
                for b in args[1:]:
                    check_expr(b)
                scopes.pop()
                return "void"

            if op == "for":
                if in_contract or len(args) < 2 or not isinstance(args[0], list) or len(args[0]) not in (3, 4) or not isinstance(args[0][0], Sym):
                    errors.append(Diagnostic("E_PARSE", "Expected (for (<var> <start> <end> [step]) <body...>)", fn=fn.name, node=sexpr_to_canonical(e)))
                    return "void"
                hdr = args[0]
                vname = hdr[0].name
                if not IDENT_RE.match(vname) or vname in RESERVED_WORDS:
                    errors.append(Diagnostic("E_NAME", f"Invalid or reserved loop variable '{vname}'", fn=fn.name, node=vname))
                for bound in hdr[1:]:
                    bt = check_expr(bound)
                    if bt != "i64":
                        errors.append(Diagnostic("E_TYPE", "'for' bounds/step must be i64", fn=fn.name, node=sexpr_to_canonical(bound), expected="i64", actual=bt))
                scopes.append({vname: ("i64", False)})
                for b in args[1:]:
                    check_expr(b)
                scopes.pop()
                return "void"

            if op == "do":
                scopes.append({})
                last_t = "void"
                for b in args:
                    last_t = check_expr(b, in_contract, allow_res)
                scopes.pop()
                return last_t

            if op == "ret":
                if in_contract:
                    errors.append(Diagnostic("E_CONTRACT", "'ret' forbidden in contracts", fn=fn.name))
                    return "void"
                if fn.ret_type == "void":
                    if args:
                        errors.append(Diagnostic("E_TYPE", "Void function cannot return a value", fn=fn.name, expected="void"))
                    return "void"
                if len(args) != 1:
                    errors.append(Diagnostic("E_ARITY", f"Expected return value of type {fn.ret_type}", fn=fn.name, expected=fn.ret_type))
                    return "void"
                rt = check_expr(args[0])
                if rt != fn.ret_type:
                    errors.append(Diagnostic("E_TYPE", "Return value type mismatch", fn=fn.name, node=sexpr_to_canonical(e), expected=fn.ret_type, actual=rt))
                return "void"

            if op in ("new_u8", "new_f64"):
                require_effect("alloc", e, in_contract)
                if len(args) != 1:
                    errors.append(Diagnostic("E_ARITY", f"'{op}' expects 1 argument (length: i64)", fn=fn.name))
                else:
                    lt = check_expr(args[0])
                    if lt != "i64":
                        errors.append(Diagnostic("E_TYPE", f"'{op}' length must be i64", fn=fn.name, expected="i64", actual=lt))
                return "buf_u8" if op == "new_u8" else "buf_f64"

            if op == "free":
                require_effect("alloc", e, in_contract)
                if len(args) != 1:
                    errors.append(Diagnostic("E_ARITY", "'free' expects 1 argument", fn=fn.name))
                else:
                    bt = check_expr(args[0])
                    if bt not in ("buf_u8", "buf_f64"):
                        errors.append(Diagnostic("E_TYPE", "'free' expects buf_u8 or buf_f64", fn=fn.name, expected="buf_u8|buf_f64", actual=bt))
                return "void"

            if op == "get":
                if len(args) != 2:
                    errors.append(Diagnostic("E_ARITY", "'get' expects 2 arguments (buf, idx)", fn=fn.name))
                    return "u8"
                bt = check_expr(args[0], in_contract, allow_res)
                it = check_expr(args[1], in_contract, allow_res)
                if it != "i64":
                    errors.append(Diagnostic("E_TYPE", "'get' index must be i64", fn=fn.name, expected="i64", actual=it))
                if bt == "buf_u8":
                    return "u8"
                if bt == "buf_f64":
                    return "f64"
                errors.append(Diagnostic("E_TYPE", "'get' target must be buf_u8 or buf_f64", fn=fn.name, expected="buf_u8|buf_f64", actual=bt))
                return "u8"

            if op == "put":
                require_effect("write", e, in_contract)
                if len(args) != 3:
                    errors.append(Diagnostic("E_ARITY", "'put' expects 3 arguments (buf, idx, val)", fn=fn.name))
                    return "void"
                bt = check_expr(args[0])
                it = check_expr(args[1])
                vt = check_expr(args[2])
                if it != "i64":
                    errors.append(Diagnostic("E_TYPE", "'put' index must be i64", fn=fn.name, expected="i64", actual=it))
                if bt == "buf_u8" and vt != "u8":
                    errors.append(Diagnostic("E_TYPE", "'put' on buf_u8 requires u8 value", fn=fn.name, expected="u8", actual=vt))
                elif bt == "buf_f64" and vt != "f64":
                    errors.append(Diagnostic("E_TYPE", "'put' on buf_f64 requires f64 value", fn=fn.name, expected="f64", actual=vt))
                elif bt not in ("buf_u8", "buf_f64"):
                    errors.append(Diagnostic("E_TYPE", "'put' target must be buf_u8 or buf_f64", fn=fn.name, expected="buf_u8|buf_f64", actual=bt))
                return "void"

            if op in ("print_i64", "print_f64"):
                require_effect("io", e, in_contract)
                exp = "i64" if op == "print_i64" else "f64"
                if len(args) != 1:
                    errors.append(Diagnostic("E_ARITY", f"'{op}' expects 1 argument", fn=fn.name))
                else:
                    at = check_expr(args[0])
                    if at != exp:
                        errors.append(Diagnostic("E_TYPE", f"'{op}' expects {exp}", fn=fn.name, expected=exp, actual=at))
                return "void"

            callee = mod.fn_map.get(op)
            if callee is None:
                errors.append(Diagnostic("E_UNDEF", f"Unknown function or operator '{op}'", fn=fn.name, node=sexpr_to_canonical(e)))
                return "i64"
            for eff in callee.effects:
                require_effect(eff, e, in_contract)
            if len(args) != len(callee.params):
                errors.append(Diagnostic("E_ARITY", f"Function '{op}' expects {len(callee.params)} args, got {len(args)}", fn=fn.name, node=sexpr_to_canonical(e)))
                return callee.ret_type
            for a, (_, pt) in zip(args, callee.params):
                at = check_expr(a, in_contract, allow_res)
                if at != pt:
                    errors.append(Diagnostic("E_TYPE", f"Argument mismatch calling '{op}'", fn=fn.name, node=sexpr_to_canonical(a), expected=pt, actual=at))
            return callee.ret_type

        for pre in fn.pres:
            pt = check_expr(pre, in_contract=True)
            if pt != "bool":
                errors.append(Diagnostic("E_CONTRACT", "pre contract must evaluate to bool", fn=fn.name, expected="bool", actual=pt))

        for post in fn.posts:
            pt = check_expr(post, in_contract=True, allow_res=True)
            if pt != "bool":
                errors.append(Diagnostic("E_CONTRACT", "post contract must evaluate to bool", fn=fn.name, expected="bool", actual=pt))

        last_t = "void"
        always_ret = False
        for b in fn.body:
            last_t = check_expr(b)
            if expr_always_returns(b):
                always_ret = True

        if fn.ret_type != "void" and not always_ret and last_t != fn.ret_type:
            errors.append(Diagnostic("E_TYPE", f"Function '{fn.name}' must return {fn.ret_type}", fn=fn.name, expected=fn.ret_type, actual=last_t))

    if errors:
        raise KaryonError(errors)


# ---------------------------------------------------------------------------
# Direct LLVM IR Code Generator (Opaque Pointers, LLVM 18–23)
# ---------------------------------------------------------------------------

LLVM_TYPE = {
    "i64": "i64",
    "f64": "double",
    "u8": "i8",
    "bool": "i1",
    "void": "void",
    "buf_u8": "ptr",
    "buf_f64": "ptr",
}


def float_to_llvm_hex(val: float) -> str:
    bits = struct.unpack(">Q", struct.pack(">d", val))[0]
    return f"0x{bits:016X}"


def escape_llvm_cstr(s: str) -> tuple[str, int]:
    b = s.encode("utf-8") + b"\x00"
    out = []
    for byte in b:
        if 32 <= byte <= 126 and byte not in (34, 92):
            out.append(chr(byte))
        else:
            out.append(f"\\{byte:02X}")
    return "".join(out), len(b)


class LLVMCodegen:
    def __init__(self, mod: Module, tier: str = "release", fma_contract: bool = True, internal_linkage: bool = True):
        self.mod = mod
        self.tier = tier  # "fast": runtime contract traps; "release": contracts cleanly elided (no UB assume!)
        self.fma_contract = fma_contract
        self.internal_linkage = internal_linkage
        self.globals: list[str] = []
        self.str_idx = 0

    def add_string_const(self, text: str) -> tuple[str, int]:
        name = f"@.str.{self.str_idx}"
        self.str_idx += 1
        esc, length = escape_llvm_cstr(text)
        self.globals.append(f'{name} = private unnamed_addr constant [{length} x i8] c"{esc}", align 1')
        return name, length

    def emit(self) -> str:
        header = [
            '; Generated by Karyon',
            'target triple = "x86_64-pc-linux-gnu"',
            '',
            'declare ptr @calloc(i64, i64)',
            'declare void @free(ptr)',
            'declare i32 @printf(ptr, ...)',
            'declare void @exit(i32)',
            'declare {i64, i1} @llvm.sadd.with.overflow.i64(i64, i64)',
            '',
        ]
        fmt_i64, _ = self.add_string_const("%lld\n")
        fmt_f64, _ = self.add_string_const("%.6f\n")
        fmt_fail, _ = self.add_string_const('{"contract_violation": "%s", "fn": "%s"}\n')
        self.fmt_i64 = fmt_i64
        self.fmt_f64 = fmt_f64
        self.fmt_fail = fmt_fail

        fn_blocks: list[str] = []
        for fn in self.mod.fns:
            fn_blocks.append(self.emit_fn(fn))

        if "main" in self.mod.fn_map:
            mfn = self.mod.fn_map["main"]
            if mfn.ret_type == "i64":
                fn_blocks.append(
                    "define i32 @main() {\n"
                    "entry:\n"
                    "  %r = call i64 @krn_main()\n"
                    "  %c = trunc i64 %r to i32\n"
                    "  ret i32 %c\n"
                    "}\n"
                )
            else:
                fn_blocks.append(
                    "define i32 @main() {\n"
                    "entry:\n"
                    "  call void @krn_main()\n"
                    "  ret i32 0\n"
                    "}\n"
                )

        return "\n".join(header + self.globals + [""] + fn_blocks)

    def emit_fn(self, fn: FnDef) -> str:
        allocas: list[str] = []
        lines: list[str] = []
        reg_i = 0
        lbl_i = 0
        terminated = False

        def new_reg(prefix: str = "t") -> str:
            nonlocal reg_i
            reg_i += 1
            return f"%{prefix}{reg_i}"

        def new_lbl(prefix: str = "L") -> str:
            nonlocal lbl_i
            lbl_i += 1
            return f"{prefix}{lbl_i}"

        def emit_line(s: str) -> None:
            lines.append("  " + s)

        def start_block(lbl: str) -> None:
            nonlocal terminated
            lines.append(f"{lbl}:")
            terminated = False

        scopes: list[dict[str, tuple[str, str]]] = [{}]
        param_scope: dict[str, tuple[str, str]] = {}

        def lookup(name: str, use_params_only: bool = False) -> tuple[str, str]:
            if use_params_only:
                return param_scope[name]
            for sc in reversed(scopes):
                if name in sc:
                    return sc[name]
            raise RuntimeError(f"Missing var {name} in codegen")

        def declare_local(name: str, ktype: str) -> str:
            ptr = new_reg(f"var_{name}_")
            allocas.append(f"  {ptr} = alloca {LLVM_TYPE[ktype]}")
            scopes[-1][name] = (ptr, ktype)
            return ptr

        # Internal linkage for all krn_* helpers + krn_main (avoids dead duplicate copies in .text)
        linkage = "internal " if self.internal_linkage else ""
        param_sig = ", ".join(f"{LLVM_TYPE[t]} %arg_{p}" for p, t in fn.params)
        fn_attrs = " noinline" if self.tier == "fast" else ""
        sig = f"define {linkage}{LLVM_TYPE[fn.ret_type]} @krn_{fn.name}({param_sig}){fn_attrs} {{"

        for pname, ptype in fn.params:
            ptr = declare_local(pname, ptype)
            param_scope[pname] = (ptr, ptype)
            emit_line(f"store {LLVM_TYPE[ptype]} %arg_{pname}, ptr {ptr}")

        res_val_reg: str | None = None

        def emit_contract_check(cond_expr: SExpr, kind: str) -> None:
            nonlocal terminated
            if self.tier == "release":
                # Cleanly elide contracts in release mode (no dead evaluation, no UB llvm.assume)
                return
            cond_v, _ = emit_expr(cond_expr, in_contract=True)
            ok_lbl = new_lbl("contract_ok_")
            fail_lbl = new_lbl("contract_fail_")
            emit_line(f"br i1 {cond_v}, label %{ok_lbl}, label %{fail_lbl}")
            start_block(fail_lbl)
            kind_sym, _ = self.add_string_const(f"{kind}:{sexpr_to_canonical(cond_expr)}")
            fn_sym, _ = self.add_string_const(fn.name)
            emit_line(f"call i32 (ptr, ...) @printf(ptr {self.fmt_fail}, ptr {kind_sym}, ptr {fn_sym})")
            emit_line("call void @exit(i32 101)")
            emit_line("unreachable")
            terminated = True
            start_block(ok_lbl)

        def emit_return(val_reg: str | None) -> None:
            nonlocal terminated, res_val_reg
            if fn.posts and self.tier != "release":
                res_val_reg = val_reg
                for post in fn.posts:
                    emit_contract_check(post, "post")
                res_val_reg = None
            if fn.ret_type == "void":
                emit_line("ret void")
            else:
                emit_line(f"ret {LLVM_TYPE[fn.ret_type]} {val_reg}")
            terminated = True

        def emit_expr(e: SExpr, in_contract: bool = False) -> tuple[str, str]:
            nonlocal terminated
            if terminated:
                return "0", "void"
            if isinstance(e, IntLit):
                return str(e.value), "i64"
            if isinstance(e, FloatLit):
                return float_to_llvm_hex(e.value), "f64"
            if isinstance(e, BoolLit):
                return ("1" if e.value else "0"), "bool"
            if isinstance(e, Sym):
                if e.name == "res" and res_val_reg is not None:
                    return res_val_reg, fn.ret_type
                ptr, kt = lookup(e.name, use_params_only=in_contract)
                r = new_reg()
                emit_line(f"{r} = load {LLVM_TYPE[kt]}, ptr {ptr}")
                return r, kt

            assert isinstance(e, list) and isinstance(e[0], Sym)
            op = e[0].name
            args = e[1:]

            if op in ("let", "mut"):
                vname = args[0].name
                rhs = args[2] if len(args) == 3 else args[1]
                val, kt = emit_expr(rhs)
                if terminated:
                    return "", "void"
                ptr = declare_local(vname, kt)
                emit_line(f"store {LLVM_TYPE[kt]} {val}, ptr {ptr}")
                return "", "void"

            if op == "set":
                vname = args[0].name
                val, kt = emit_expr(args[1])
                if terminated:
                    return "", "void"
                ptr, _ = lookup(vname)
                emit_line(f"store {LLVM_TYPE[kt]} {val}, ptr {ptr}")
                return "", "void"

            if op in BIN_ARITH:
                v1, t1 = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                v2, _ = emit_expr(args[1], in_contract)
                if terminated:
                    return "", "void"
                r = new_reg()
                if t1 == "i64":
                    inst = {"+": "add", "-": "sub", "*": "mul", "/": "sdiv", "%": "srem"}[op]
                    emit_line(f"{r} = {inst} i64 {v1}, {v2}")
                else:
                    inst = {"+": "fadd", "-": "fsub", "*": "fmul", "/": "fdiv"}[op]
                    fmf = "contract " if (self.fma_contract and self.tier == "release" and op in ("+", "-", "*")) else ""
                    emit_line(f"{r} = {inst} {fmf}double {v1}, {v2}")
                return r, t1

            if op in BIN_CMP:
                v1, t1 = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                v2, _ = emit_expr(args[1], in_contract)
                if terminated:
                    return "", "void"
                r = new_reg()
                if t1 == "f64":
                    # IEEE-754: != is unordered not-equal (une) so NaN != NaN is true
                    pred = {"<": "olt", "<=": "ole", ">": "ogt", ">=": "oge", "==": "oeq", "!=": "une"}[op]
                    emit_line(f"{r} = fcmp {pred} double {v1}, {v2}")
                elif t1 == "u8":
                    pred = {"<": "ult", "<=": "ule", ">": "ugt", ">=": "uge", "==": "eq", "!=": "ne"}[op]
                    emit_line(f"{r} = icmp {pred} i8 {v1}, {v2}")
                elif t1 == "bool":
                    pred = {"==": "eq", "!=": "ne"}[op]
                    emit_line(f"{r} = icmp {pred} i1 {v1}, {v2}")
                else:
                    pred = {"<": "slt", "<=": "sle", ">": "sgt", ">=": "sge", "==": "eq", "!=": "ne"}[op]
                    emit_line(f"{r} = icmp {pred} i64 {v1}, {v2}")
                return r, "bool"

            if op in BIN_LOGIC:
                res_ptr = new_reg("logic_")
                allocas.append(f"  {res_ptr} = alloca i1")
                v1, _ = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                emit_line(f"store i1 {v1}, ptr {res_ptr}")
                rhs_lbl = new_lbl("logic_rhs_")
                end_lbl = new_lbl("logic_end_")
                if op == "&&":
                    emit_line(f"br i1 {v1}, label %{rhs_lbl}, label %{end_lbl}")
                else:
                    emit_line(f"br i1 {v1}, label %{end_lbl}, label %{rhs_lbl}")
                start_block(rhs_lbl)
                v2, _ = emit_expr(args[1], in_contract)
                if not terminated:
                    emit_line(f"store i1 {v2}, ptr {res_ptr}")
                    emit_line(f"br label %{end_lbl}")
                start_block(end_lbl)
                r = new_reg()
                emit_line(f"{r} = load i1, ptr {res_ptr}")
                return r, "bool"

            if op in UNARY_OPS:
                v, t1 = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                r = new_reg()
                if op == "!":
                    emit_line(f"{r} = xor i1 {v}, 1")
                    return r, "bool"
                if op == "neg":
                    if t1 == "i64":
                        emit_line(f"{r} = sub i64 0, {v}")
                    else:
                        emit_line(f"{r} = fneg double {v}")
                    return r, t1
                if op == "i2f":
                    emit_line(f"{r} = sitofp i64 {v} to double")
                    return r, "f64"
                if op == "f2i":
                    emit_line(f"{r} = fptosi double {v} to i64")
                    return r, "i64"
                if op == "i2u8":
                    emit_line(f"{r} = trunc i64 {v} to i8")
                    return r, "u8"
                if op == "u82i":
                    emit_line(f"{r} = zext i8 {v} to i64")
                    return r, "i64"

            if op == "if":
                expr_t = fn.expr_types.get(id(e), "void")
                res_ptr = None
                if expr_t != "void":
                    res_ptr = new_reg("ifres_")
                    allocas.append(f"  {res_ptr} = alloca {LLVM_TYPE[expr_t]}")
                cond_v, _ = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                then_lbl = new_lbl("then_")
                else_lbl = new_lbl("else_") if len(args) == 3 else None
                end_lbl = new_lbl("endif_")
                emit_line(f"br i1 {cond_v}, label %{then_lbl}, label %{else_lbl or end_lbl}")

                start_block(then_lbl)
                scopes.append({})
                tv, _ = emit_expr(args[1], in_contract)
                scopes.pop()
                then_term = terminated
                if not then_term:
                    if res_ptr is not None:
                        emit_line(f"store {LLVM_TYPE[expr_t]} {tv}, ptr {res_ptr}")
                    emit_line(f"br label %{end_lbl}")

                else_term = False
                if else_lbl is not None:
                    start_block(else_lbl)
                    scopes.append({})
                    ev, _ = emit_expr(args[2], in_contract)
                    scopes.pop()
                    else_term = terminated
                    if not else_term:
                        if res_ptr is not None:
                            emit_line(f"store {LLVM_TYPE[expr_t]} {ev}, ptr {res_ptr}")
                        emit_line(f"br label %{end_lbl}")

                if then_term and else_term:
                    terminated = True
                    return "", expr_t
                start_block(end_lbl)
                if res_ptr is not None:
                    r = new_reg()
                    emit_line(f"{r} = load {LLVM_TYPE[expr_t]}, ptr {res_ptr}")
                    return r, expr_t
                return "", "void"

            if op == "while":
                cond_lbl = new_lbl("wcond_")
                body_lbl = new_lbl("wbody_")
                end_lbl = new_lbl("wend_")
                emit_line(f"br label %{cond_lbl}")
                start_block(cond_lbl)
                cv, _ = emit_expr(args[0])
                if not terminated:
                    emit_line(f"br i1 {cv}, label %{body_lbl}, label %{end_lbl}")
                start_block(body_lbl)
                scopes.append({})
                for b in args[1:]:
                    emit_expr(b)
                scopes.pop()
                if not terminated:
                    emit_line(f"br label %{cond_lbl}")
                start_block(end_lbl)
                return "", "void"

            if op == "for":
                hdr = args[0]
                vname = hdr[0].name
                start_v, _ = emit_expr(hdr[1])
                if terminated:
                    return "", "void"
                end_v, _ = emit_expr(hdr[2])
                if terminated:
                    return "", "void"
                if len(hdr) == 4:
                    step_v, _ = emit_expr(hdr[3])
                    if terminated:
                        return "", "void"
                else:
                    step_v = "1"
                idx_ptr = new_reg(f"for_{vname}_")
                allocas.append(f"  {idx_ptr} = alloca i64")
                emit_line(f"store i64 {start_v}, ptr {idx_ptr}")
                cond_lbl = new_lbl("fcond_")
                body_lbl = new_lbl("fbody_")
                step_lbl = new_lbl("fstep_")
                end_lbl = new_lbl("fend_")
                emit_line(f"br label %{cond_lbl}")
                start_block(cond_lbl)
                cur = new_reg()
                emit_line(f"{cur} = load i64, ptr {idx_ptr}")
                # Support positive, negative, and zero step safely (zero step exits immediately)
                is_pos = new_reg()
                is_neg = new_reg()
                lt_r = new_reg()
                gt_r = new_reg()
                pos_ok = new_reg()
                neg_ok = new_reg()
                cmp_r = new_reg()
                emit_line(f"{is_pos} = icmp sgt i64 {step_v}, 0")
                emit_line(f"{is_neg} = icmp slt i64 {step_v}, 0")
                emit_line(f"{lt_r} = icmp slt i64 {cur}, {end_v}")
                emit_line(f"{gt_r} = icmp sgt i64 {cur}, {end_v}")
                emit_line(f"{pos_ok} = and i1 {is_pos}, {lt_r}")
                emit_line(f"{neg_ok} = and i1 {is_neg}, {gt_r}")
                emit_line(f"{cmp_r} = or i1 {pos_ok}, {neg_ok}")
                emit_line(f"br i1 {cmp_r}, label %{body_lbl}, label %{end_lbl}")
                start_block(body_lbl)
                scopes.append({vname: (idx_ptr, "i64")})
                for b in args[1:]:
                    emit_expr(b)
                scopes.pop()
                if not terminated:
                    emit_line(f"br label %{step_lbl}")
                start_block(step_lbl)
                cur2 = new_reg()
                ov_pair = new_reg()
                nxt = new_reg()
                ov = new_reg()
                emit_line(f"{cur2} = load i64, ptr {idx_ptr}")
                emit_line(f"{ov_pair} = call {{i64, i1}} @llvm.sadd.with.overflow.i64(i64 {cur2}, i64 {step_v})")
                emit_line(f"{nxt} = extractvalue {{i64, i1}} {ov_pair}, 0")
                emit_line(f"{ov} = extractvalue {{i64, i1}} {ov_pair}, 1")
                emit_line(f"store i64 {nxt}, ptr {idx_ptr}")
                emit_line(f"br i1 {ov}, label %{end_lbl}, label %{cond_lbl}")
                start_block(end_lbl)
                return "", "void"

            if op == "do":
                scopes.append({})
                val, kt = "", "void"
                for b in args:
                    val, kt = emit_expr(b, in_contract)
                    if terminated:
                        break
                scopes.pop()
                return val, kt

            if op == "ret":
                if fn.ret_type == "void":
                    emit_return(None)
                else:
                    v, _ = emit_expr(args[0])
                    if not terminated:
                        emit_return(v)
                return "", "void"

            if op == "new_u8":
                n_v, _ = emit_expr(args[0])
                if terminated:
                    return "", "void"
                r = new_reg()
                emit_line(f"{r} = call ptr @calloc(i64 {n_v}, i64 1)")
                return r, "buf_u8"

            if op == "new_f64":
                n_v, _ = emit_expr(args[0])
                if terminated:
                    return "", "void"
                r = new_reg()
                emit_line(f"{r} = call ptr @calloc(i64 {n_v}, i64 8)")
                return r, "buf_f64"

            if op == "free":
                p_v, _ = emit_expr(args[0])
                if terminated:
                    return "", "void"
                emit_line(f"call void @free(ptr {p_v})")
                return "", "void"

            if op == "get":
                p_v, bt = emit_expr(args[0], in_contract)
                if terminated:
                    return "", "void"
                i_v, _ = emit_expr(args[1], in_contract)
                if terminated:
                    return "", "void"
                et = "u8" if bt == "buf_u8" else "f64"
                lt = LLVM_TYPE[et]
                gep = new_reg()
                r = new_reg()
                emit_line(f"{gep} = getelementptr inbounds {lt}, ptr {p_v}, i64 {i_v}")
                emit_line(f"{r} = load {lt}, ptr {gep}")
                return r, et

            if op == "put":
                p_v, bt = emit_expr(args[0])
                if terminated:
                    return "", "void"
                i_v, _ = emit_expr(args[1])
                if terminated:
                    return "", "void"
                val_v, _ = emit_expr(args[2])
                if terminated:
                    return "", "void"
                et = "u8" if bt == "buf_u8" else "f64"
                lt = LLVM_TYPE[et]
                gep = new_reg()
                emit_line(f"{gep} = getelementptr inbounds {lt}, ptr {p_v}, i64 {i_v}")
                emit_line(f"store {lt} {val_v}, ptr {gep}")
                return "", "void"

            if op == "print_i64":
                v, _ = emit_expr(args[0])
                if terminated:
                    return "", "void"
                emit_line(f"call i32 (ptr, ...) @printf(ptr {self.fmt_i64}, i64 {v})")
                return "", "void"

            if op == "print_f64":
                v, _ = emit_expr(args[0])
                if terminated:
                    return "", "void"
                emit_line(f"call i32 (ptr, ...) @printf(ptr {self.fmt_f64}, double {v})")
                return "", "void"

            callee = self.mod.fn_map[op]
            evaled = []
            for a in args:
                ev = emit_expr(a, in_contract)
                if terminated:
                    return "", "void"
                evaled.append(ev)
            arg_str = ", ".join(f"{LLVM_TYPE[t]} {v}" for v, t in evaled)
            if callee.ret_type == "void":
                emit_line(f"call void @krn_{op}({arg_str})")
                return "", "void"
            r = new_reg()
            emit_line(f"{r} = call {LLVM_TYPE[callee.ret_type]} @krn_{op}({arg_str})")
            return r, callee.ret_type

        for pre in fn.pres:
            emit_contract_check(pre, "pre")

        last_val, last_t = "", "void"
        for b in fn.body:
            last_val, last_t = emit_expr(b)

        if not terminated:
            if fn.ret_type == "void":
                emit_return(None)
            else:
                emit_return(last_val)

        return "\n".join([sig, "entry:"] + allocas + lines + ["}", ""])


# ---------------------------------------------------------------------------
# Pure-Python ELF64 Section Reader & SHF_ALLOC Sections Digest
# ---------------------------------------------------------------------------

SHF_ALLOC = 0x2
SHT_NOBITS = 8
ELF_MACHINE_NAMES = {
    62: "x86_64",
    183: "aarch64",
}
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def decompress_single_zstd_frame(raw_slice: bytes) -> bytes:
    """Decompress exactly one zstd frame with zero trailing/unused bytes."""
    dec = zstd.ZstdDecompressor()
    out = dec.decompress(raw_slice)
    if not dec.eof or dec.unused_data:
        raise KaryonError([Diagnostic("E_ELF", "Slice does not contain an exact single zstd frame")])
    return out


def _pread_exact(fd: int, offset: int, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    cur = offset
    while remaining > 0:
        chunk = os.pread(fd, remaining, cur)
        if not chunk:
            raise KaryonError([Diagnostic("E_ELF", "Unexpected EOF reading ELF64 bytes")])
        chunks.append(chunk)
        cur += len(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


@dataclass
class ELFSection:
    name: str
    sh_type: int
    sh_flags: int
    sh_addr: int
    sh_offset: int
    sh_size: int
    data: bytes


def read_elf64_headers_and_machine(fd: int) -> tuple[list[ELFSection], int]:
    """Read ONLY ELF64 header, section header table, and shstrtab via os.pread (zero read-ahead)."""
    ehdr = _pread_exact(fd, 0, 64)
    if len(ehdr) < 64 or ehdr[:4] != b"\x7fELF" or ehdr[4] != 2 or ehdr[5] != 1:
        raise KaryonError([Diagnostic("E_ELF", "Input is not a 64-bit little-endian ELF binary")])
    e_machine = struct.unpack_from("<H", ehdr, 18)[0]
    e_shoff = struct.unpack_from("<Q", ehdr, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", ehdr, 58)
    sht_bytes = _pread_exact(fd, e_shoff, e_shentsize * e_shnum)
    raw_hdrs: list[tuple[int, int, int, int, int, int]] = []
    for i in range(e_shnum):
        off = i * e_shentsize
        raw_hdrs.append(struct.unpack_from("<IIQQQQ", sht_bytes, off))
    _, _, _, _, str_off, str_size = raw_hdrs[e_shstrndx]
    strtab = _pread_exact(fd, str_off, str_size)

    secs: list[ELFSection] = []
    for sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size in raw_hdrs:
        end = strtab.find(b"\x00", sh_name)
        name = strtab[sh_name:end].decode("utf-8", errors="replace")
        secs.append(ELFSection(name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, b""))
    return secs, e_machine


def read_elf64_headers(f) -> list[ELFSection]:
    secs, _ = read_elf64_headers_and_machine(f.fileno())
    return secs


def read_elf64_section_list_with_machine(path: Path) -> tuple[list[ELFSection], int]:
    """Read all ELF64 sections preserving duplicates in section-table order."""
    try:
        with path.open("rb", buffering=0) as f:
            fd = f.fileno()
            hdrs, e_machine = read_elf64_headers_and_machine(fd)
            out: list[ELFSection] = []
            for s in hdrs:
                if s.sh_type == SHT_NOBITS:
                    sec_bytes = b""
                else:
                    sec_bytes = _pread_exact(fd, s.sh_offset, s.sh_size)
                out.append(ELFSection(s.name, s.sh_type, s.sh_flags, s.sh_addr, s.sh_offset, s.sh_size, sec_bytes))
            return out, e_machine
    except OSError as exc:
        raise KaryonError([Diagnostic("E_IO", str(exc))]) from exc


def read_elf64_section_list(path: Path) -> list[ELFSection]:
    secs, _ = read_elf64_section_list_with_machine(path)
    return secs


def read_elf64_sections(path: Path) -> dict[str, ELFSection]:
    return {s.name: s for s in read_elf64_section_list(path)}


def hash_alloc_sections(secs: list[ELFSection] | dict[str, ELFSection]) -> str:
    """Deterministic SHA-256 over every SHF_ALLOC ELF section (format 2.1: preserves duplicates in table order)."""
    sec_list = list(secs.values()) if isinstance(secs, dict) else secs
    h = hashlib.sha256()
    for idx_i, sec in enumerate(sec_list):
        if (sec.sh_flags & SHF_ALLOC) != 0:
            h.update(struct.pack("<I", idx_i))
            h.update(sec.name.encode("utf-8") + b"\x00")
            h.update(struct.pack("<IQQ", sec.sh_type, sec.sh_addr, sec.sh_size))
            h.update(sec.data)
    return h.hexdigest()


def hash_alloc_sections_v20(secs: dict[str, ELFSection]) -> str:
    """Legacy format 2.0 SHA-256 over sorted unique SHF_ALLOC ELF sections (for verifying historical v2.0 artifacts)."""
    h = hashlib.sha256()
    for name in sorted(secs):
        sec = secs[name]
        if (sec.sh_flags & SHF_ALLOC) != 0:
            h.update(sec.name.encode("utf-8") + b"\x00")
            h.update(struct.pack("<IQQ", sec.sh_type, sec.sh_addr, sec.sh_size))
            h.update(sec.data)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Truly Lazy Chromatin Index + Per-Function zstd AST Packing
# ---------------------------------------------------------------------------

def get_clang_version() -> str:
    res = subprocess.run(["clang", "--version"], capture_output=True, text=True)
    return res.stdout.splitlines()[0].strip() if res.returncode == 0 and res.stdout else "unknown"


def build_binary(
    src: str,
    out_path: Path,
    tier: str = "release",
    embed_ast: bool = True,
    snapshot_uri: str = "",
    fma_contract: bool = True,
    internal_linkage: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    mod = parse_module(src)
    check_module(mod)
    compute_content_hashes(mod)
    t_check = time.perf_counter()

    # Pack each function body independently compressed with zstd for TRUE lazy unfolding!
    ast_blob = bytearray()
    fn_interfaces: list[dict[str, Any]] = []
    ast_raw_total = 0
    for fn in mod.fns:
        fn_canon = fn.canonical_source().encode("utf-8")
        ast_raw_total += len(fn_canon)
        fn_zstd = zstd.compress(fn_canon, level=12)
        off = len(ast_blob)
        ast_blob.extend(fn_zstd)
        fn_interfaces.append(fn.interface_dict(ast_offset=off, ast_zstd_len=len(fn_zstd)))

    # Build-time round-trip integrity self-check (catches any serialization/lexing mismatch!)
    reconstructed = f"(mod {mod.name} " + " ".join(
        decompress_single_zstd_frame(bytes(ast_blob[fi["ast_offset"] : fi["ast_offset"] + fi["ast_zstd_len"]])).decode("utf-8")
        for fi in fn_interfaces
    ) + ")"
    rt_mod = parse_module(reconstructed)
    check_module(rt_mod)
    compute_content_hashes(rt_mod)
    if rt_mod.merkle_root != mod.merkle_root:
        raise KaryonError([Diagnostic("E_ROUNDTRIP", "Canonical AST serialization failed round-trip Merkle verification")])

    ll_code = LLVMCodegen(mod, tier=tier, fma_contract=fma_contract, internal_linkage=internal_linkage).emit()
    t_ir = time.perf_counter()

    opt_flags = ["-O0"] if tier == "fast" else ["-O3", "-march=native"]
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        ll_file = td_path / "mod.ll"
        clean_bin = td_path / "clean_bin"
        ll_file.write_text(ll_code, encoding="utf-8")

        cmd = ["clang", *opt_flags, "-Wno-override-module", str(ll_file), "-o", str(clean_bin)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise KaryonError([Diagnostic("E_CODEGEN", f"clang failed: {res.stderr.strip()}")])
        t_clang = time.perf_counter()

        clean_secs = read_elf64_section_list(clean_bin)
        alloc_sha256 = hash_alloc_sections(clean_secs)
        clean_size = clean_bin.stat().st_size

        idx_payload = json.dumps(
            {
                "format": FORMAT_VERSION,
                "module": mod.name,
                "merkle_root": mod.merkle_root,
                "order": [fn.name for fn in mod.fns],
                "functions": fn_interfaces,
            },
            separators=(",", ":"),
        ).encode("utf-8")

        prov_payload = json.dumps(
            {
                "format": FORMAT_VERSION,
                "module": mod.name,
                "merkle_root": mod.merkle_root,
                "alloc_sections_sha256": alloc_sha256,
                "compiler": COMPILER_VERSION,
                "target_arch": platform.machine(),
                "clang": get_clang_version(),
                "opt_flags": opt_flags,
                "fma_contract": fma_contract,
                "internal_linkage": internal_linkage,
                "tier": tier,
                "ast_embedded": embed_ast,
                "ast_raw_bytes": ast_raw_total if embed_ast else 0,
                "ast_zstd_bytes": len(ast_blob) if embed_ast else 0,
                "snapshot_uri": snapshot_uri or f"karyon://merkle/{mod.merkle_root}",
            },
            separators=(",", ":"),
        ).encode("utf-8")

        idx_file = td_path / "karyon.idx"
        ast_file = td_path / "karyon.ast"
        prov_file = td_path / "karyon.prov"
        idx_file.write_bytes(idx_payload)
        ast_file.write_bytes(bytes(ast_blob))
        prov_file.write_bytes(prov_payload)

        # In --no-embed mode, omit BOTH .karyon.ast and .karyon.idx (stripped: only .karyon.prov remains)
        obj_cmd = [
            "objcopy",
            "--add-section", f".karyon.prov={prov_file}",
            "--set-section-flags", ".karyon.prov=contents,readonly",
        ]
        if embed_ast:
            obj_cmd += [
                "--add-section", f".karyon.idx={idx_file}",
                "--set-section-flags", ".karyon.idx=contents,readonly",
                "--add-section", f".karyon.ast={ast_file}",
                "--set-section-flags", ".karyon.ast=contents,readonly",
            ]
        obj_cmd += [str(clean_bin), str(out_path)]
        res2 = subprocess.run(obj_cmd, capture_output=True, text=True)
        if res2.returncode != 0:
            raise KaryonError([Diagnostic("E_PACK", f"objcopy failed: {res2.stderr.strip()}")])
        os.chmod(out_path, 0o755)
        t_pack = time.perf_counter()

    return {
        "ok": True,
        "output": str(out_path),
        "module": mod.name,
        "merkle_root": mod.merkle_root,
        "alloc_sections_sha256": alloc_sha256,
        "tier": tier,
        "functions": {fn.name: fn.content_hash for fn in mod.fns},
        "sizes": {
            "clean_elf_bytes": clean_size,
            "final_elf_bytes": out_path.stat().st_size,
            "idx_bytes": len(idx_payload) if embed_ast else 0,
            "ast_raw_bytes": ast_raw_total,
            "ast_zstd_bytes": len(ast_blob) if embed_ast else 0,
            "prov_bytes": len(prov_payload),
        },
        "timings_ms": {
            "parse_check_hash": round((t_check - t0) * 1000, 2),
            "ir_emit": round((t_ir - t_check) * 1000, 2),
            "clang_aot": round((t_clang - t_ir) * 1000, 2),
            "elf_pack": round((t_pack - t_clang) * 1000, 2),
            "total": round((t_pack - t0) * 1000, 2),
        },
    }


def read_index_only(bin_path: Path) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Truly lazy inspect: unbuffered os.pread of ONLY ELF headers, .karyon.idx, and .karyon.prov (never reads .text or .karyon.ast)."""
    try:
        with bin_path.open("rb", buffering=0) as f:
            fd = f.fileno()
            hdrs_list, _ = read_elf64_headers_and_machine(fd)
            hdrs = {s.name: s for s in hdrs_list}
            if ".karyon.prov" not in hdrs:
                raise KaryonError([Diagnostic("E_ELF", f"{bin_path} does not contain Karyon sections")])
            prov_h = hdrs[".karyon.prov"]
            prov = json.loads(_pread_exact(fd, prov_h.sh_offset, prov_h.sh_size).decode("utf-8"))
            idx = None
            if ".karyon.idx" in hdrs:
                idx_h = hdrs[".karyon.idx"]
                idx = json.loads(_pread_exact(fd, idx_h.sh_offset, idx_h.sh_size).decode("utf-8"))
            return idx, prov
    except OSError as exc:
        raise KaryonError([Diagnostic("E_IO", str(exc))]) from exc


def find_fn_entry(idx: dict[str, Any], target: str) -> dict[str, Any]:
    t = target.lstrip("#")
    if not t:
        raise KaryonError([Diagnostic("E_NOT_FOUND", "Empty function name or hash target")])
    exact = [f for f in idx["functions"] if f["name"] == target or f["hash"] == t]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise KaryonError([Diagnostic("E_AMBIGUOUS", f"Ambiguous target '{target}' matches {[f['name'] for f in exact]}")])
    prefixes = [f for f in idx["functions"] if f["hash"].startswith(t)]
    if len(prefixes) == 1:
        return prefixes[0]
    if len(prefixes) > 1:
        raise KaryonError([Diagnostic("E_AMBIGUOUS", f"Hash prefix '{target}' matches multiple functions: {[f['name'] for f in prefixes]}")])
    raise KaryonError([Diagnostic("E_NOT_FOUND", f"Function or hash '{target}' not found in binary")])


def unfold_single_fn(bin_path: Path, target: str) -> dict[str, Any]:
    """Truly lazy unfold: unbuffered os.pread of ONLY the requested slice inside .karyon.ast and single-frame decompression."""
    try:
        with bin_path.open("rb", buffering=0) as f:
            fd = f.fileno()
            hdrs_list, _ = read_elf64_headers_and_machine(fd)
            hdrs = {s.name: s for s in hdrs_list}
            if ".karyon.prov" not in hdrs:
                raise KaryonError([Diagnostic("E_ELF", f"{bin_path} does not contain Karyon sections")])
            prov_h = hdrs[".karyon.prov"]
            prov = json.loads(_pread_exact(fd, prov_h.sh_offset, prov_h.sh_size).decode("utf-8"))
            if ".karyon.idx" not in hdrs or ".karyon.ast" not in hdrs:
                raise KaryonError([Diagnostic("E_STRIPPED", f"Embedded AST stripped; snapshot URI: {prov['snapshot_uri']}")])
            idx_h = hdrs[".karyon.idx"]
            idx = json.loads(_pread_exact(fd, idx_h.sh_offset, idx_h.sh_size).decode("utf-8"))
            entry = find_fn_entry(idx, target)
            ast_hdr = hdrs[".karyon.ast"]
            off, zlen = entry.get("ast_offset"), entry.get("ast_zstd_len")
            if not _is_strict_int(off) or not _is_strict_int(zlen) or off < 0 or zlen <= 0 or off + zlen > ast_hdr.sh_size:
                raise KaryonError([Diagnostic("E_ELF", f"Corrupt slice bounds for '{entry['name']}'")])
            slice_bytes = _pread_exact(fd, ast_hdr.sh_offset + off, zlen)
            fn_src = decompress_single_zstd_frame(slice_bytes).decode("utf-8")
            return {
                "name": entry["name"],
                "hash": entry["hash"],
                "zstd_bytes_read": zlen,
                "total_ast_section_bytes": ast_hdr.sh_size,
                "canonical_source": fn_src,
            }
    except OSError as exc:
        raise KaryonError([Diagnostic("E_IO", str(exc))]) from exc


def extract_all_sources(bin_path: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    secs = read_elf64_sections(bin_path)
    if ".karyon.prov" not in secs:
        raise KaryonError([Diagnostic("E_ELF", f"{bin_path} does not contain Karyon sections")])
    prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
    if ".karyon.idx" not in secs or ".karyon.ast" not in secs:
        raise KaryonError([Diagnostic("E_STRIPPED", f"Embedded AST stripped; snapshot URI: {prov['snapshot_uri']}")])
    idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
    ast_bytes = secs[".karyon.ast"].data
    fn_srcs: dict[str, str] = {}
    for entry in idx["functions"]:
        off, zlen = entry.get("ast_offset"), entry.get("ast_zstd_len")
        if not _is_strict_int(off) or not _is_strict_int(zlen) or off < 0 or zlen <= 0 or off + zlen > len(ast_bytes):
            raise KaryonError([Diagnostic("E_ELF", f"Corrupt slice bounds for '{entry['name']}'")])
        fn_srcs[entry["name"]] = decompress_single_zstd_frame(ast_bytes[off : off + zlen]).decode("utf-8")
    return idx, prov, fn_srcs


def verify_binary(bin_path: Path) -> dict[str, Any]:
    sec_list, e_machine = read_elf64_section_list_with_machine(bin_path)
    secs = {s.name: s for s in sec_list}
    if ".karyon.prov" not in secs:
        raise KaryonError([Diagnostic("E_ELF", f"{bin_path} does not contain Karyon sections")])
    karyon_secs = [s for s in sec_list if s.name.startswith(".karyon.")]
    karyon_names = [s.name for s in karyon_secs]
    # Reject duplicate .karyon.* sections or unexpected non-ALLOC violations
    no_dup_karyon = len(karyon_names) == len(set(karyon_names))
    non_alloc_ok = no_dup_karyon and all((s.sh_flags & SHF_ALLOC) == 0 for s in karyon_secs)

    try:
        prov = json.loads(secs[".karyon.prov"].data.decode("utf-8"))
    except Exception:
        raise KaryonError([Diagnostic("E_ELF", "Malformed .karyon.prov JSON")])
    if not isinstance(prov, dict):
        raise KaryonError([Diagnostic("E_ELF", "Malformed .karyon.prov object")])

    prov_fmt = prov.get("format")
    is_current_fmt = prov_fmt == FORMAT_VERSION
    is_legacy_fmt = prov_fmt in LEGACY_FORMAT_VERSIONS
    prov_format_ok = is_current_fmt or is_legacy_fmt

    elf_arch = ELF_MACHINE_NAMES.get(e_machine)
    prov_arch = prov.get("target_arch")
    if is_current_fmt:
        arch_ok = isinstance(prov_arch, str) and elf_arch is not None and prov_arch == elf_arch
    else:
        arch_ok = (prov_arch is None) or (isinstance(prov_arch, str) and elf_arch is not None and prov_arch == elf_arch)

    prov_module = prov.get("module")
    prov_merkle = prov.get("merkle_root")
    prov_core_ok = (
        isinstance(prov_module, str)
        and bool(IDENT_RE.match(prov_module))
        and isinstance(prov_merkle, str)
        and bool(HEX64_RE.match(prov_merkle))
        and arch_ok
    )

    # 1. Verify all SHF_ALLOC ELF sections match recorded digest (format 2.1 list-order, or legacy 2.0)
    if is_current_fmt:
        actual_alloc_sha = hash_alloc_sections(sec_list)
    elif is_legacy_fmt:
        actual_alloc_sha = hash_alloc_sections_v20(secs)
    else:
        actual_alloc_sha = ""
    alloc_digest_ok = prov_format_ok and (actual_alloc_sha == prov.get("alloc_sections_sha256"))

    has_ast_sec = ".karyon.ast" in secs
    has_idx_sec = ".karyon.idx" in secs
    ast_verified: bool | str
    idx_matches_ast: bool | str
    recomputed_merkle: str | None = None

    if has_ast_sec and has_idx_sec:
        try:
            idx = json.loads(secs[".karyon.idx"].data.decode("utf-8"))
            ast_bytes = secs[".karyon.ast"].data
            prov_zlen = prov.get("ast_zstd_bytes")
            prov_rlen = prov.get("ast_raw_bytes")
            meta_ok = (
                prov_format_ok
                and prov_core_ok
                and isinstance(idx, dict)
                and idx.get("format") == prov_fmt
                and prov.get("ast_embedded") is True
                and prov_module == idx.get("module")
                and _is_strict_int(prov_zlen)
                and prov_zlen == len(ast_bytes) > 0
                and _is_strict_int(prov_rlen)
                and prov_rlen > 0
            )
            # Validate EVERY per-function slice individually: strict int bounds (rejecting bool),
            # full non-overlapping partition, exact single zstd frame (no trailing unused_data),
            # and exact parsed function name matching the index entry.
            slices_ok = True
            fn_srcs: dict[str, str] = {}
            covered = 0
            raw_sum = 0
            funcs_raw = idx.get("functions", []) if isinstance(idx, dict) else []
            if not isinstance(funcs_raw, list) or not all(
                isinstance(fi, dict) and _is_strict_int(fi.get("ast_offset")) and _is_strict_int(fi.get("ast_zstd_len"))
                for fi in funcs_raw
            ):
                slices_ok = False
            else:
                for entry in sorted(funcs_raw, key=lambda fi: fi["ast_offset"]):
                    off, zlen = entry["ast_offset"], entry["ast_zstd_len"]
                    if off != covered or zlen <= 0 or off + zlen > len(ast_bytes):
                        slices_ok = False
                        break
                    covered += zlen
                    raw_slice = ast_bytes[off : off + zlen]
                    raw_bytes = decompress_single_zstd_frame(raw_slice)
                    raw_sum += len(raw_bytes)
                    fn_text = raw_bytes.decode("utf-8")
                    forms = parse_sexpr(fn_text)
                    if len(forms) != 1:
                        slices_ok = False
                        break
                    parsed_fn = parse_fn_def(forms[0])
                    if parsed_fn.name != entry.get("name"):
                        slices_ok = False
                        break
                    fn_srcs[entry["name"]] = fn_text
                order_list = idx.get("order", [])
                if (
                    covered != len(ast_bytes)
                    or raw_sum != prov_rlen
                    or not isinstance(order_list, list)
                    or len(fn_srcs) != len(order_list)
                    or set(fn_srcs.keys()) != set(order_list)
                ):
                    slices_ok = False

            if meta_ok and slices_ok:
                full_src = f"(mod {idx['module']} " + " ".join(fn_srcs[n] for n in idx["order"]) + ")"
                mod = parse_module(full_src)
                check_module(mod)
                compute_content_hashes(mod)
                recomputed_merkle = mod.merkle_root
                ast_verified = (recomputed_merkle == prov_merkle == idx.get("merkle_root"))
                expected_ifaces = [mod.fn_map[n].interface_dict() for n in idx["order"]]
                actual_ifaces = [
                    {k: v for k, v in fi.items() if k not in ("ast_offset", "ast_zstd_len")}
                    for fi in idx["functions"]
                ]
                idx_matches_ast = (expected_ifaces == actual_ifaces)
            else:
                ast_verified = False
                idx_matches_ast = False
        except Exception:
            ast_verified = False
            idx_matches_ast = False
        overall_ok = non_alloc_ok and alloc_digest_ok and prov_core_ok and bool(ast_verified) and bool(idx_matches_ast)
    elif not has_ast_sec and not has_idx_sec:
        ast_verified = "skipped_stripped"
        idx_matches_ast = "skipped_stripped"
        stripped_meta_ok = (
            prov_format_ok
            and prov_core_ok
            and prov.get("ast_embedded") is False
            and _is_strict_int(prov.get("ast_zstd_bytes"))
            and prov.get("ast_zstd_bytes") == 0
            and _is_strict_int(prov.get("ast_raw_bytes"))
            and prov.get("ast_raw_bytes") == 0
        )
        overall_ok = non_alloc_ok and alloc_digest_ok and stripped_meta_ok
    else:
        # Incomplete half-stripped container (.karyon.ast without .karyon.idx or vice versa)
        ast_verified = False
        idx_matches_ast = False
        overall_ok = False

    return {
        "ok": overall_ok,
        "binary": str(bin_path),
        "format": prov_fmt,
        "legacy_format": is_legacy_fmt,
        "sections_present": karyon_names,
        "non_alloc_flags_ok": non_alloc_ok,
        "alloc_sections_digest_ok": alloc_digest_ok,
        "target_arch_ok": arch_ok,
        "ast_merkle_verified": ast_verified,
        "idx_matches_ast": idx_matches_ast,
        "merkle_root": prov.get("merkle_root"),
        "recomputed_merkle": recomputed_merkle,
        "text_bytes": secs[".text"].sh_size if ".text" in secs else 0,
        "karyon_ast_bytes": secs[".karyon.ast"].sh_size if ".karyon.ast" in secs else 0,
        "karyon_idx_bytes": secs[".karyon.idx"].sh_size if ".karyon.idx" in secs else 0,
        "karyon_prov_bytes": secs[".karyon.prov"].sh_size,
        "snapshot_uri": prov.get("snapshot_uri"),
    }


def patch_binary(bin_path: Path, target: str, patch_src: str, out_path: Path, tier: str | None = None) -> dict[str, Any]:
    idx, prov, fn_srcs = extract_all_sources(bin_path)
    entry = find_fn_entry(idx, target)
    fn_name = entry["name"]
    forms = parse_sexpr(patch_src)
    if len(forms) != 1:
        raise KaryonError([Diagnostic("E_PARSE", "Patch file must contain exactly one (fn ...) definition")])
    new_fn = parse_fn_def(forms[0])
    order = list(idx["order"])
    if new_fn.name != fn_name:
        order = [new_fn.name if x == fn_name else x for x in order]
        del fn_srcs[fn_name]
    fn_srcs[new_fn.name] = new_fn.canonical_source()
    full_src = f"(mod {idx['module']} " + " ".join(fn_srcs[n] for n in order) + ")"
    return build_binary(
        full_src,
        out_path,
        tier=tier or prov["tier"],
        embed_ast=True,
        fma_contract=prov.get("fma_contract", True),
    )


# ---------------------------------------------------------------------------
# Deterministic Human-Readable Pseudocode Projector (View, not storage)
# ---------------------------------------------------------------------------

def project_expr_pseudo(e: SExpr, indent: int = 0) -> str:
    pad = "  " * indent
    if isinstance(e, IntLit):
        return str(e.value)
    if isinstance(e, FloatLit):
        return format_float_canonical(e.value)
    if isinstance(e, BoolLit):
        return "true" if e.value else "false"
    if isinstance(e, Sym):
        return e.name
    if not e or not isinstance(e[0], Sym):
        return sexpr_to_canonical(e)
    op = e[0].name
    a = e[1:]
    if op in ("let", "mut"):
        kw = "let" if op == "let" else "let mut"
        if len(a) == 3:
            return f"{kw} {a[0].name}: {a[1].name} = {project_expr_pseudo(a[2])}"
        return f"{kw} {a[0].name} = {project_expr_pseudo(a[1])}"
    if op == "set":
        return f"{a[0].name} = {project_expr_pseudo(a[1])}"
    if op in BIN_ARITH | BIN_CMP | BIN_LOGIC:
        return f"({project_expr_pseudo(a[0])} {op} {project_expr_pseudo(a[1])})"
    if op == "!":
        return f"!{project_expr_pseudo(a[0])}"
    if op == "neg":
        return f"-{project_expr_pseudo(a[0])}"
    if op in ("i2f", "f2i", "i2u8", "u82i"):
        return f"{op}({project_expr_pseudo(a[0])})"
    if op == "get":
        return f"{project_expr_pseudo(a[0])}[{project_expr_pseudo(a[1])}]"
    if op == "put":
        return f"{project_expr_pseudo(a[0])}[{project_expr_pseudo(a[1])}] = {project_expr_pseudo(a[2])}"
    if op == "ret":
        return f"return {project_expr_pseudo(a[0])}" if a else "return"
    if op == "if":
        cond = project_expr_pseudo(a[0])
        if len(a) == 2:
            return f"if {cond} {{\n{pad}  {project_expr_pseudo(a[1], indent + 1)}\n{pad}}}"
        return f"if {cond} {{\n{pad}  {project_expr_pseudo(a[1], indent + 1)}\n{pad}}} else {{\n{pad}  {project_expr_pseudo(a[2], indent + 1)}\n{pad}}}"
    if op == "while":
        body = "\n".join(f"{pad}  {project_expr_pseudo(b, indent + 1)}" for b in a[1:])
        return f"while {project_expr_pseudo(a[0])} {{\n{body}\n{pad}}}"
    if op == "for":
        hdr = a[0]
        step = f" step {project_expr_pseudo(hdr[3])}" if len(hdr) == 4 else ""
        body = "\n".join(f"{pad}  {project_expr_pseudo(b, indent + 1)}" for b in a[1:])
        return f"for {hdr[0].name} in {project_expr_pseudo(hdr[1])}..{project_expr_pseudo(hdr[2])}{step} {{\n{body}\n{pad}}}"
    if op == "do":
        return "\n".join(f"{pad}{project_expr_pseudo(b, indent)}" for b in a).lstrip()
    return f"{op}({', '.join(project_expr_pseudo(x) for x in a)})"


def project_fn_pseudo(fn: FnDef) -> str:
    params = ", ".join(f"{p}: {t}" for p, t in fn.params)
    eff = "pure" if not fn.effects else "+".join(fn.effects)
    lines = [f"fn {fn.name}({params}) -> {fn.ret_type}  // #{fn.content_hash[:12]} [{eff}]"]
    for pre in fn.pres:
        lines.append(f"  requires {project_expr_pseudo(pre)}")
    for post in fn.posts:
        lines.append(f"  ensures  {project_expr_pseudo(post)}")
    lines.append("{")
    for b in fn.body:
        lines.append(f"  {project_expr_pseudo(b, 1)}")
    lines.append("}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        print(json.dumps({"ok": False, "errors": [{"code": "E_CLI", "message": message}]}, indent=2), file=sys.stderr)
        sys.exit(1)


def main(argv: list[str] | None = None) -> int:
    ap = JsonArgumentParser(prog="karyon", description="Karyon Canonical Language Compiler & Self-Carrying ELF Toolchain")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="Parse, type/effect check, and hash a .krn file")
    p_chk.add_argument("src", type=Path)

    p_bld = sub.add_parser("build", help="Compile .krn to self-carrying native ELF binary")
    p_bld.add_argument("src", type=Path)
    p_bld.add_argument("-o", "--output", type=Path, required=True)
    p_bld.add_argument("--tier", choices=["fast", "release"], default="release")
    p_bld.add_argument("--no-embed", action="store_true", help="Omit .karyon.ast and .karyon.idx (keep only .karyon.prov)")
    p_bld.add_argument("--snapshot-uri", default="")
    p_bld.add_argument("--no-fma", action="store_true", help="Disable LLVM FMA contraction flag on float ops")

    p_ins = sub.add_parser("inspect", help="Chromatin-folded view: reads ONLY .karyon.idx + .karyon.prov (zero body decompression)")
    p_ins.add_argument("binary", type=Path)
    p_ins.add_argument("--compact", action="store_true", help="Emit compact single-line JSON for low-token agent contexts")
    p_ins.add_argument("--agent", action="store_true", help="Emit ultra-compact S-expression chromatin headers with 8-hex hash prefixes")

    p_unf = sub.add_parser("unfold", help="Lazily decompress a single function from .karyon.ast by name or hash")
    p_unf.add_argument("binary", type=Path)
    p_unf.add_argument("target")

    p_view = sub.add_parser("view", help="Project canonical source from binary or .krn into human-readable pseudocode")
    p_view.add_argument("path", type=Path)
    p_view.add_argument("--fn", default="")

    p_pat = sub.add_parser("patch", help="Offline binary-to-binary rebuild: replace one function and recompile")
    p_pat.add_argument("binary", type=Path)
    p_pat.add_argument("target")
    p_pat.add_argument("patch_file", type=Path)
    p_pat.add_argument("-o", "--output", type=Path, required=True)
    p_pat.add_argument("--tier", choices=["fast", "release"], default=None)

    p_ver = sub.add_parser("verify", help="Verify SHF_ALLOC section digest, non-ALLOC flags, index & AST integrity")
    p_ver.add_argument("binary", type=Path)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "check":
            mod = parse_module(args.src.read_text(encoding="utf-8"))
            check_module(mod)
            compute_content_hashes(mod)
            print(json.dumps({
                "ok": True,
                "module": mod.name,
                "merkle_root": mod.merkle_root,
                "functions": [fn.interface_dict() for fn in mod.fns],
            }, indent=2))
            return 0

        if args.cmd == "build":
            info = build_binary(
                args.src.read_text(encoding="utf-8"),
                args.output,
                tier=args.tier,
                embed_ast=not args.no_embed,
                snapshot_uri=args.snapshot_uri,
                fma_contract=not args.no_fma,
            )
            print(json.dumps(info, indent=2))
            return 0

        if args.cmd == "inspect":
            idx, prov = read_index_only(args.binary)
            if args.agent and idx is not None:
                lines = [f"(idx {idx['module']} #{idx['merkle_root'][:12]}"]
                for f in idx["functions"]:
                    ps = " ".join(f"({p} {t})" for p, t in f["params"])
                    ef = " ".join(f["effects"])
                    cs = " ".join([f"(pre {x})" for x in f["pre"]] + [f"(post {x})" for x in f["post"]])
                    tail = f" {cs}" if cs else ""
                    lines.append(f"  (sig {f['name']} ({ps}) {f['ret']} ({ef}){tail} #{f['hash'][:8]})")
                lines[-1] += ")"
                print("\n".join(lines))
                return 0
            payload = {"chromatin_index": idx, "provenance": prov}
            if args.compact:
                print(json.dumps(payload, separators=(",", ":")))
            else:
                print(json.dumps(payload, indent=2))
            return 0

        if args.cmd == "unfold":
            print(json.dumps(unfold_single_fn(args.binary, args.target), indent=2))
            return 0

        if args.cmd == "view":
            if args.path.suffix == ".krn":
                src = args.path.read_text(encoding="utf-8")
            else:
                idx, _, fn_srcs = extract_all_sources(args.path)
                src = f"(mod {idx['module']} " + " ".join(fn_srcs[n] for n in idx["order"]) + ")"
            mod = parse_module(src)
            check_module(mod)
            compute_content_hashes(mod)
            if args.fn:
                if args.fn not in mod.fn_map:
                    raise KaryonError([Diagnostic("E_NOT_FOUND", f"Function '{args.fn}' not found")])
                fns = [mod.fn_map[args.fn]]
            else:
                fns = mod.fns
            print("\n\n".join(project_fn_pseudo(fn) for fn in fns))
            return 0

        if args.cmd == "patch":
            info = patch_binary(args.binary, args.target, args.patch_file.read_text(encoding="utf-8"), args.output, tier=args.tier)
            print(json.dumps(info, indent=2))
            return 0

        if args.cmd == "verify":
            res = verify_binary(args.binary)
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1

    except KaryonError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(json.dumps({"ok": False, "errors": [Diagnostic("E_INTERNAL", str(exc)).to_dict()]}, indent=2), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
