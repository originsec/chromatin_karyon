#!/usr/bin/env python3
"""Multi-Crate Rust Workspace Chromatin Container Toolchain (Format 2.3).

Wraps real Cargo workspaces (like BurntSushi/ripgrep) inside a self-carrying
Format 2.3 chromatin container (chromatin_scale/chromatin_v3.py):
  - .karyon.idx  : Sharded KIDX v3 binary index (64-fn shards + 12-bit Binary Fuse
                   Filters + call graph + heuristic Rust effects + micro-tags)
  - .karyon.ast  : Lossless KAST section with trained zstd dictionary and
                   independently framed per-function zstd slices, plus a workspace
                   scaffold/manifest preamble enabling byte-exact reconstruction
  - .karyon.sem  : Optional regeneratable semantic routing cache (excluded from
                   publisher Ed25519 signature)
  - .karyon.prov : Complete ELF runtime-plane digest (elf_runtime_sha256), Cargo
                   build metadata, Cargo.lock SHA-256 / vendor snapshot URI, and
                   optional Ed25519 publisher signature

Zero-source workflow:
  1. `lookup` / `scope` / `search` read only the relevant KIDX v3 shards + KSEM
     (<1 ms, zero .rs files decompressed).
  2. `unfold` uses unbuffered os.pread to decompress ONE single Rust function slice.
  3. `patch` reconstructs the full Cargo workspace into a temp dir directly from
     the compiled ELF binary + verified vendor snapshot, substitutes the patched
     Rust function, runs `cargo build --release --offline --locked`, strips,
     re-packs Format 2.3, re-signs with Ed25519, and verifies end to end.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_REPO_CANDIDATES = [
    Path(__file__).resolve().parent.parent,
    Path.cwd(),
]
if os.environ.get("CHROMATIN_KARYON_ROOT"):
    _REPO_CANDIDATES.insert(0, Path(os.environ["CHROMATIN_KARYON_ROOT"]))
for _cand in _REPO_CANDIDATES:
    if (_cand / "chromatin_scale").is_dir():
        if str(_cand) not in sys.path:
            sys.path.insert(0, str(_cand))
        break

from chromatin_scale import chromatin_v3 as c3  # noqa: E402

# ---------------------------------------------------------------------------
# Lexer-Aware Rust Function Slicer (100% Byte-Lossless Roundtrip)
# ---------------------------------------------------------------------------

RUST_FN_QUALIFIERS = frozenset({"pub", "default", "const", "async", "unsafe", "extern"})
RUST_IDENT_START = re.compile(r"[A-Za-z_]")
RUST_IDENT_CONT = re.compile(r"[A-Za-z0-9_]")
RUST_KEYWORDS = frozenset(
    {
        "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else",
        "enum", "extern", "false", "fn", "for", "if", "impl", "in", "let", "loop",
        "match", "mod", "move", "mut", "pub", "ref", "return", "self", "Self",
        "static", "struct", "super", "trait", "true", "type", "unsafe", "use",
        "where", "while", "macro_rules",
    }
)
AMBIGUOUS_CALL_NAMES = frozenset(
    {
        "new", "default", "from", "into", "clone", "fmt", "drop", "eq", "ne",
        "cmp", "partial_cmp", "hash", "deref", "as_ref", "as_mut", "len",
        "is_empty", "iter", "next", "push", "pop", "get", "set", "clear",
        "read", "write", "flush", "build", "error", "ok", "err", "some", "none",
        "unwrap", "expect", "map", "and_then", "or_else", "collect", "to_string",
        "to_owned", "as_str", "as_bytes", "with_capacity", "capacity",
    }
)


def tokenize_rust(src: str) -> list[tuple[str, str, int, int]]:
    """Tokenize Rust source into (kind, text, start, end), skipping comments/whitespace.

    Handles Rust 2024 comments (including nested /* /* */ */), normal/byte/c strings,
    raw strings r#"..."# / br#"..."# / cr#"..."#, and char literals vs lifetimes.
    """
    n = len(src)
    i = 0
    tokens: list[tuple[str, str, int, int]] = []
    prev_kind = ""

    while i < n:
        ch = src[i]
        # Whitespace
        if ch in " \t\r\n":
            i += 1
            continue
        # Line comment
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] != "\n":
                i += 1
            continue
        # Nested block comment
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if src[i] == "/" and i + 1 < n and src[i + 1] == "*":
                    depth += 1
                    i += 2
                elif src[i] == "*" and i + 1 < n and src[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue

        # Raw strings: r"...", r#"..."#, br#"..."#, cr#"..."#
        raw_prefix = 0
        if ch == "r":
            raw_prefix = 1
        elif ch in ("b", "c") and i + 1 < n and src[i + 1] == "r":
            raw_prefix = 2
        if raw_prefix:
            j = i + raw_prefix
            hashes = 0
            while j < n and src[j] == "#":
                hashes += 1
                j += 1
            if j < n and src[j] == '"':
                start = i
                j += 1
                end_seq = '"' + ("#" * hashes)
                found = src.find(end_seq, j)
                i = (found + len(end_seq)) if found != -1 else n
                tokens.append(("STR", src[start:i], start, i))
                prev_kind = "STR"
                continue

        # Byte / C string literal: b"..." or c"..."
        if ch in ("b", "c") and i + 1 < n and src[i + 1] == '"':
            start = i
            i += 2
            while i < n:
                if src[i] == "\\":
                    i += 2
                elif src[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            tokens.append(("STR", src[start:i], start, i))
            prev_kind = "STR"
            continue

        # Byte char literal: b'...' (including b'\\', b'\'', b'\x7f')
        if ch == "b" and i + 1 < n and src[i + 1] == "'":
            start = i
            i += 2
            if i < n and src[i] == "\\":
                i += 1
                if i < n:
                    i += 1
            while i < n and src[i] != "'":
                i += 1
            if i < n:
                i += 1
            tokens.append(("CHAR", src[start:i], start, i))
            prev_kind = "CHAR"
            continue

        # Normal string literal
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if src[i] == "\\":
                    i += 2
                elif src[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            tokens.append(("STR", src[start:i], start, i))
            prev_kind = "STR"
            continue

        # Char literal vs lifetime ('a vs 'x' / '\\' / '\'' / '\n' / '\x7f' / '\u{...}')
        if ch == "'":
            start = i
            # Escape char literal: '\...'
            if i + 1 < n and src[i + 1] == "\\":
                i += 2
                if i < n and src[i] == "u" and i + 1 < n and src[i + 1] == "{":
                    # Unicode escape '\u{...}'
                    i += 2
                    while i < n and src[i] != "}" and src[i] != "\n":
                        i += 1
                    if i < n and src[i] == "}":
                        i += 1
                elif i < n:
                    # Advance past escaped character (handles '\\', '\'', '\n', '\x..' cleanly)
                    i += 1
                while i < n and src[i] != "'" and src[i] != "\n":
                    i += 1
                if i < n and src[i] == "'":
                    i += 1
                tokens.append(("CHAR", src[start:i], start, i))
                prev_kind = "CHAR"
                continue
            # Single-character literal: 'c' (where c != '\n' and next char is ')
            if i + 2 < n and src[i + 1] != "'" and src[i + 1] != "\n" and src[i + 2] == "'":
                i += 3
                tokens.append(("CHAR", src[start:i], start, i))
                prev_kind = "CHAR"
                continue
            # Otherwise it's a lifetime like 'a or 'static or '_
            i += 1
            while i < n and (src[i].isalnum() or src[i] == "_"):
                i += 1
            tokens.append(("LIFETIME", src[start:i], start, i))
            prev_kind = "LIFETIME"
            continue

        # Raw identifier r#ident
        if ch == "r" and i + 1 < n and src[i + 1] == "#" and i + 2 < n and (src[i + 2].isalpha() or src[i + 2] == "_"):
            start = i
            i += 2
            while i < n and (src[i].isalnum() or src[i] == "_"):
                i += 1
            tokens.append(("IDENT", src[start:i], start, i))
            prev_kind = "IDENT"
            continue

        # Identifier / keyword
        if ch.isalpha() or ch == "_":
            start = i
            i += 1
            while i < n and (src[i].isalnum() or src[i] == "_"):
                i += 1
            tokens.append(("IDENT", src[start:i], start, i))
            prev_kind = "IDENT"
            continue

        # Numbers
        if ch.isdigit():
            start = i
            i += 1
            while i < n and (src[i].isalnum() or src[i] == "_"):
                i += 1
            tokens.append(("NUM", src[start:i], start, i))
            prev_kind = "NUM"
            continue

        # Two-char punctuation we care about
        if i + 1 < n and src[i : i + 2] in ("::", "->", "=>"):
            tok = src[i : i + 2]
            tokens.append(("PUNCT", tok, i, i + 2))
            prev_kind = tok
            i += 2
            continue

        # Single-char punctuation
        tokens.append(("PUNCT", ch, i, i + 1))
        prev_kind = ch
        i += 1

    return tokens


def _find_matching_delim(
    tokens: list[tuple[str, str, int, int]], open_idx: int, open_ch: str, close_ch: str
) -> int:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        if tokens[idx][0] == "PUNCT":
            if tokens[idx][1] == open_ch:
                depth += 1
            elif tokens[idx][1] == close_ch:
                depth -= 1
                if depth == 0:
                    return idx
    return -1


def _skip_angle_brackets(tokens: list[tuple[str, str, int, int]], idx: int) -> int:
    """If tokens[idx] is '<', skip balanced generics `<...>` and return index after '>'."""
    if idx >= len(tokens) or tokens[idx][1] != "<":
        return idx
    depth = 0
    j = idx
    while j < len(tokens):
        t = tokens[j][1]
        if t == "<":
            depth += 1
        elif t == ">":
            depth -= 1
            if depth == 0:
                return j + 1
        elif t in ("(", "[", "{"):
            close_ch = {"(": ")", "[": "]", "{": "}"}[t]
            end_j = _find_matching_delim(tokens, j, t, close_ch)
            if end_j == -1:
                return idx
            j = end_j
        elif t == ";":
            return idx
        j += 1
    return idx


def _extract_impl_type_label(tokens: list[tuple[str, str, int, int]], impl_idx: int, brace_idx: int) -> str:
    """Produce a short readable label for an `impl ... {` header, e.g. `Searcher` or `Write::Standard`."""
    j = impl_idx + 1
    if j < brace_idx and tokens[j][1] == "<":
        j = _skip_angle_brackets(tokens, j)
    # Scan tokens until `where` or `{`, tracking `for`
    parts: list[str] = []
    for_pos = -1
    k = j
    while k < brace_idx:
        tok = tokens[k][1]
        if tok == "where":
            break
        if tok == "for" and for_pos == -1:
            for_pos = len(parts)
            k += 1
            continue
        if tok == "<":
            k = _skip_angle_brackets(tokens, k)
            continue
        if tok in ("(", "["):
            end_k = _find_matching_delim(tokens, k, tok, ")" if tok == "(" else "]")
            if end_k == -1:
                break
            k = end_k + 1
            continue
        if tokens[k][0] == "IDENT":
            parts.append(tok)
        k += 1
    if for_pos != -1 and for_pos < len(parts):
        # Trait for Type -> Type::Trait or just Type (keep Type foremost for readability)
        target_ty = parts[-1] if parts[for_pos:] else "Anon"
        trait_ty = parts[for_pos - 1] if for_pos > 0 else ""
        return f"{target_ty}<{trait_ty}>" if trait_ty else target_ty
    return parts[-1] if parts else "Impl"


def _module_prefix_from_path(rel_path: str) -> str:
    """Convert `crates/core/flags/doc/version.rs` -> `core::flags::doc::version`."""
    p = rel_path.replace("\\", "/")
    if p.startswith("crates/"):
        p = p[len("crates/") :]
    p = re.sub(r"/src/", "/", p)
    if p.endswith("/mod.rs"):
        p = p[: -len("/mod.rs")]
    elif p.endswith("/lib.rs"):
        p = p[: -len("/lib.rs")]
    elif p.endswith(".rs"):
        p = p[:-3]
    return "::".join(seg for seg in p.split("/") if seg)


def _scan_rust_effects(fn_src: str) -> list[str]:
    """Heuristic local scan of Rust function source for coarse effect tags."""
    effs: set[str] = set()
    if re.search(
        r"\b(println!|eprintln!|print!|eprint!|stdin|stdout|stderr|BufRead|BufWriter|File::|io::Result|std::io|Write\b|Read\b)",
        fn_src,
    ):
        effs.add("io")
    if re.search(
        r"\b(Vec::|String::|Box::|HashMap::|BTreeMap::|HashSet::|BTreeSet::|vec!|format!|to_string\(|to_owned\(|into_boxed|collect::<|with_capacity\()",
        fn_src,
    ):
        effs.add("alloc")
    if re.search(r"(&mut\s|\bmut\s|\.push\(|\.push_str\(|\.insert\(|\.clear\(|\.truncate\(|write!\(|writeln!\()", fn_src):
        effs.add("write")
    if re.search(
        r"\b(unsafe\s*\{|\bunsafe\s+fn\b|libc::|Command::|std::env|std::fs|std::process|std::thread|Mmap|mmap)",
        fn_src,
    ):
        effs.add("sys")
    return sorted(effs)


def _parse_sig_metadata(sig_text: str) -> tuple[str, list[list[str]], str]:
    """Extract normalized one-line signature, best-effort param pairs, and return type."""
    one_line = re.sub(r"\s+", " ", sig_text).strip()
    # Find param list `(...)` after `fn <name>[<generics>]`
    m = re.search(r"\bfn\s+[A-Za-z_][A-Za-z0-9_]*", one_line)
    params: list[list[str]] = []
    ret = "()"
    if m:
        pos = m.end()
        # Skip generics `<...>`
        if pos < len(one_line) and one_line[pos] == "<":
            depth = 0
            while pos < len(one_line):
                if one_line[pos] == "<":
                    depth += 1
                elif one_line[pos] == ">":
                    depth -= 1
                    if depth == 0:
                        pos += 1
                        break
                pos += 1
        lp = one_line.find("(", pos)
        if lp != -1:
            depth = 0
            rp = -1
            for k in range(lp, len(one_line)):
                if one_line[k] == "(":
                    depth += 1
                elif one_line[k] == ")":
                    depth -= 1
                    if depth == 0:
                        rp = k
                        break
            if rp != -1:
                param_str = one_line[lp + 1 : rp].strip()
                if param_str:
                    # Split top-level commas
                    parts: list[str] = []
                    cur: list[str] = []
                    d = 0
                    for ch in param_str:
                        if ch in "(<[{":
                            d += 1
                        elif ch in ")>]}":
                            d = max(0, d - 1)
                        if ch == "," and d == 0:
                            parts.append("".join(cur).strip())
                            cur = []
                        else:
                            cur.append(ch)
                    if cur:
                        parts.append("".join(cur).strip())
                    for p in parts[:32]:
                        if not p:
                            continue
                        if ":" in p:
                            pn, pt = p.split(":", 1)
                            params.append([pn.strip()[:120], pt.strip()[:240]])
                        else:
                            params.append([p[:120], "Self"])
                tail = one_line[rp + 1 :].strip()
                if tail.startswith("->"):
                    ret_part = tail[2:].strip()
                    w_idx = re.search(r"\bwhere\b", ret_part)
                    if w_idx:
                        ret_part = ret_part[: w_idx.start()].strip()
                    ret = ret_part[:512] or "()"
    return one_line[:4096], params, ret


def extract_rust_file_functions(
    rel_path: str, src: str, used_names: set[str]
) -> tuple[str, list[dict[str, Any]]]:
    """Extract all item-level `fn` definitions (top-level, mod, impl, trait default) from a .rs file.

    Returns (scaffold_src, extracted_fn_records) where replacing each `/*@KARYON_FN:<name>@*/`
    marker in `scaffold_src` with the function's exact source slice reproduces `src` byte-for-byte.
    """
    tokens = tokenize_rust(src)
    n_tok = len(tokens)
    base_mod = _module_prefix_from_path(rel_path)
    extracted: list[dict[str, Any]] = []

    def walk_block(start_tok: int, end_tok: int, scope_stack: list[str]) -> None:
        i = start_tok
        stmt_start_tok: int | None = None

        while i < end_tok:
            kind, text, s_off, e_off = tokens[i]

            # Skip outer/inner attributes `#[...]` and `#![...]`
            if kind == "PUNCT" and text == "#":
                j = i + 1
                if j < end_tok and tokens[j][1] == "!":
                    j += 1
                if j < end_tok and tokens[j][1] == "[":
                    close_b = _find_matching_delim(tokens, j, "[", "]")
                    if close_b != -1 and close_b < end_tok:
                        stmt_start_tok = None
                        i = close_b + 1
                        continue

            # Track qualifier start for a potential `fn` / `mod` / `impl` / `trait`
            if kind == "IDENT" and text in RUST_FN_QUALIFIERS:
                if stmt_start_tok is None:
                    stmt_start_tok = i
                # Handle `pub(...)` or `extern "C"`
                if text == "pub" and i + 1 < end_tok and tokens[i + 1][1] == "(":
                    close_p = _find_matching_delim(tokens, i + 1, "(", ")")
                    if close_p != -1 and close_p < end_tok:
                        i = close_p + 1
                        continue
                if text == "extern" and i + 1 < end_tok and tokens[i + 1][0] == "STR":
                    i += 2
                    continue
                i += 1
                continue

            # `mod foo { ... }`
            if kind == "IDENT" and text == "mod" and i + 2 < end_tok and tokens[i + 1][0] == "IDENT":
                mod_name = tokens[i + 1][1]
                stmt_start_tok = None
                if tokens[i + 2][1] == "{":
                    close_b = _find_matching_delim(tokens, i + 2, "{", "}")
                    if close_b != -1 and close_b < end_tok:
                        walk_block(i + 3, close_b, scope_stack + [mod_name])
                        i = close_b + 1
                        continue
                # `mod foo;`
                i += 2
                continue

            # `impl ... { ... }`
            if kind == "IDENT" and text == "impl":
                stmt_start_tok = None
                # Find the opening `{` of the impl block (skipping generics/parens)
                j = i + 1
                brace_idx = -1
                while j < end_tok:
                    tj = tokens[j][1]
                    if tj == "{":
                        brace_idx = j
                        break
                    if tj == ";":
                        break
                    if tj in ("(", "["):
                        end_j = _find_matching_delim(tokens, j, tj, ")" if tj == "(" else "]")
                        if end_j == -1:
                            break
                        j = end_j + 1
                        continue
                    j += 1
                if brace_idx != -1:
                    close_b = _find_matching_delim(tokens, brace_idx, "{", "}")
                    if close_b != -1 and close_b < end_tok:
                        impl_lbl = _extract_impl_type_label(tokens, i, brace_idx)
                        walk_block(brace_idx + 1, close_b, scope_stack + [impl_lbl])
                        i = close_b + 1
                        continue
                i += 1
                continue

            # `trait Name ... { ... }`
            if kind == "IDENT" and text == "trait" and i + 1 < end_tok and tokens[i + 1][0] == "IDENT":
                trait_name = tokens[i + 1][1]
                stmt_start_tok = None
                j = i + 2
                brace_idx = -1
                while j < end_tok:
                    tj = tokens[j][1]
                    if tj == "{":
                        brace_idx = j
                        break
                    if tj == ";":
                        break
                    if tj in ("(", "["):
                        end_j = _find_matching_delim(tokens, j, tj, ")" if tj == "(" else "]")
                        if end_j == -1:
                            break
                        j = end_j + 1
                        continue
                    j += 1
                if brace_idx != -1:
                    close_b = _find_matching_delim(tokens, brace_idx, "{", "}")
                    if close_b != -1 and close_b < end_tok:
                        walk_block(brace_idx + 1, close_b, scope_stack + [trait_name])
                        i = close_b + 1
                        continue
                i += 1
                continue

            # `fn <name>... { ... }`
            if kind == "IDENT" and text == "fn" and i + 1 < end_tok and tokens[i + 1][0] == "IDENT":
                fn_short = tokens[i + 1][1]
                fn_start_tok = stmt_start_tok if stmt_start_tok is not None else i
                stmt_start_tok = None

                # Find matching `(` for parameters, then scan forward to `{` or `;`
                j = i + 2
                if j < end_tok and tokens[j][1] == "<":
                    j = _skip_angle_brackets(tokens, j)
                if j < end_tok and tokens[j][1] == "(":
                    close_p = _find_matching_delim(tokens, j, "(", ")")
                    if close_p != -1 and close_p < end_tok:
                        k = close_p + 1
                        brace_idx = -1
                        semi_idx = -1
                        while k < end_tok:
                            tk = tokens[k][1]
                            if tk == "{":
                                brace_idx = k
                                break
                            if tk == ";":
                                semi_idx = k
                                break
                            if tk in ("(", "["):
                                end_k = _find_matching_delim(tokens, k, tk, ")" if tk == "(" else "]")
                                if end_k == -1:
                                    break
                                k = end_k + 1
                                continue
                            k += 1
                        if brace_idx != -1:
                            close_b = _find_matching_delim(tokens, brace_idx, "{", "}")
                            if close_b != -1 and close_b < end_tok:
                                span_start = tokens[fn_start_tok][2]
                                span_end = tokens[close_b][3]
                                sig_src = src[span_start : tokens[brace_idx][2]]
                                fn_src = src[span_start:span_end]

                                # Build unique canonical symbol name
                                base_sym = "::".join([base_mod, *scope_stack, fn_short])
                                sym = base_sym
                                suffix = 2
                                while sym in used_names:
                                    sym = f"{base_sym}@{suffix}"
                                    suffix += 1
                                used_names.add(sym)

                                sig_line, params, ret = _parse_sig_metadata(sig_src)
                                extracted.append(
                                    {
                                        "name": sym,
                                        "short_name": fn_short,
                                        "file": rel_path,
                                        "span_start": span_start,
                                        "span_end": span_end,
                                        "signature": sig_line,
                                        "params": params,
                                        "ret": ret,
                                        "effects": _scan_rust_effects(fn_src),
                                        "source": fn_src,
                                    }
                                )
                                i = close_b + 1
                                continue
                        elif semi_idx != -1:
                            i = semi_idx + 1
                            continue
                i += 1
                continue

            # Skip any other braced/parenthesized/bracketed block at item level
            # (e.g., struct, enum, macro_rules!, const blocks, static blocks, macro invocations)
            if kind == "PUNCT" and text in ("{", "(", "["):
                stmt_start_tok = None
                close_d = _find_matching_delim(tokens, i, text, {"{": "}", "(": ")", "[": "]"}[text])
                if close_d != -1 and close_d < end_tok:
                    i = close_d + 1
                    continue

            if kind == "PUNCT" and text == ";":
                stmt_start_tok = None
            elif kind == "IDENT" and text in (
                "use", "struct", "enum", "type", "static", "macro_rules", "union", "extern"
            ):
                stmt_start_tok = None

            i += 1

    walk_block(0, n_tok, [])

    # Build byte-exact scaffold by replacing extracted spans with markers
    extracted.sort(key=lambda r: r["span_start"])
    parts: list[str] = []
    cursor = 0
    for rec in extracted:
        s, e = rec["span_start"], rec["span_end"]
        assert s >= cursor, f"Overlapping fn spans in {rel_path}: {rec['name']}"
        parts.append(src[cursor:s])
        parts.append(f"/*@KARYON_FN:{rec['name']}@*/")
        cursor = e
    parts.append(src[cursor:])
    scaffold = "".join(parts)

    # Assert byte-for-byte lossless reconstruction immediately!
    rebuilt = scaffold
    for rec in extracted:
        rebuilt = rebuilt.replace(f"/*@KARYON_FN:{rec['name']}@*/", rec["source"], 1)
    assert rebuilt == src, f"Lossless roundtrip check failed for {rel_path}"

    return scaffold, extracted


# ---------------------------------------------------------------------------
# Workspace Collection & Call-Graph Extraction
# ---------------------------------------------------------------------------

CALL_RE = re.compile(r"(?:\b|::|\.)([A-Za-z_][A-Za-z0-9_]*)\s*(?:::<[^>]*>)?\s*\(")


def collect_cargo_workspace(workspace_dir: Path) -> dict[str, Any]:
    """Collect all build-essential files & extract all Rust functions across the workspace."""
    workspace_dir = workspace_dir.resolve()

    # Essential non-.rs build files: Cargo.toml, Cargo.lock, crates/*/Cargo.toml, include_str! assets
    static_files: dict[str, str] = {}
    for top in ("Cargo.toml", "Cargo.lock", "build.rs"):
        p = workspace_dir / top
        if p.exists():
            if top == "build.rs":
                continue  # build.rs handled below as .rs or static
            static_files[top] = p.read_text(encoding="utf-8")

    # Include build.rs as static file (it's a build script, not compiled into rg)
    if (workspace_dir / "build.rs").exists():
        static_files["build.rs"] = (workspace_dir / "build.rs").read_text(encoding="utf-8")

    # Collect member Cargo.toml files and compile-time included templates/scripts under crates/
    rs_files: list[Path] = []
    for p in sorted((workspace_dir / "crates").rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(workspace_dir).as_posix()
        # Skip benches, examples, and crate-level integration test files (not needed for --bin rg)
        parts = rel.split("/")
        if any(seg in ("benches", "examples", "tests") for seg in parts[2:]):
            continue
        if p.name == "Cargo.toml":
            static_files[rel] = p.read_text(encoding="utf-8")
        elif p.suffix == ".rs":
            rs_files.append(p)
        elif p.suffix in (".fish", ".sh", ".zsh", ".help", ".1"):
            static_files[rel] = p.read_text(encoding="utf-8")

    # Stub tests/tests.rs if Cargo.toml declares [[test]] path = "tests/tests.rs"
    if 'path = "tests/tests.rs"' in static_files.get("Cargo.toml", ""):
        static_files["tests/tests.rs"] = "// placeholder for --bin rg offline rebuild\n"

    # Extract functions from every workspace .rs file
    used_names: set[str] = set()
    scaffolds: dict[str, str] = {}
    all_fns: list[dict[str, Any]] = []
    total_loc = 0
    total_rs_bytes = 0

    for p in rs_files:
        rel = p.relative_to(workspace_dir).as_posix()
        raw = p.read_text(encoding="utf-8")
        total_loc += raw.count("\n") + (1 if raw and not raw.endswith("\n") else 0)
        total_rs_bytes += len(raw.encode("utf-8"))
        scaffold, recs = extract_rust_file_functions(rel, raw, used_names)
        scaffolds[rel] = scaffold
        all_fns.extend(recs)

    # Build clean workspace call graph: resolve short names to same-file, then same-crate,
    # then globally unique short names (skipping ubiquitous trait/collection method names).
    by_file_short: dict[tuple[str, str], list[str]] = {}
    by_crate_short: dict[tuple[str, str], list[str]] = {}
    by_global_short: dict[str, list[str]] = {}

    for rec in all_fns:
        crate_name = rec["file"].split("/")[1] if rec["file"].startswith("crates/") else "root"
        sn = rec["short_name"]
        by_file_short.setdefault((rec["file"], sn), []).append(rec["name"])
        by_crate_short.setdefault((crate_name, sn), []).append(rec["name"])
        by_global_short.setdefault(sn, []).append(rec["name"])

    for rec in all_fns:
        crate_name = rec["file"].split("/")[1] if rec["file"].startswith("crates/") else "root"
        calls: set[str] = set()
        # Scan only the body (after first `{`) to avoid self-matching signature
        brace = rec["source"].find("{")
        body = rec["source"][brace + 1 :] if brace != -1 else rec["source"]
        for m in CALL_RE.finditer(body):
            callee_short = m.group(1)
            if callee_short in RUST_KEYWORDS or callee_short in AMBIGUOUS_CALL_NAMES:
                continue
            # Resolution priority: same file -> same crate -> globally unique
            cands = by_file_short.get((rec["file"], callee_short))
            if not cands:
                cands = by_crate_short.get((crate_name, callee_short))
            if not cands:
                g = by_global_short.get(callee_short)
                if g and len(g) <= 2:
                    cands = g
            if cands:
                for target in cands[:4]:
                    if target != rec["name"]:
                        calls.add(target)
        rec["calls_fns"] = sorted(calls)

    # Bundle scaffolds + static files into canonical JSON preamble
    preamble_obj = {
        "schema": "chromatin.cargo.workspace.v1",
        "static_files": static_files,
        "scaffolds": scaffolds,
    }
    preamble_bytes = json.dumps(
        preamble_obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False
    ).encode("utf-8")

    cargo_lock_sha256 = hashlib.sha256(
        static_files.get("Cargo.lock", "").encode("utf-8")
    ).hexdigest()

    return {
        "functions": all_fns,
        "preamble_bytes": preamble_bytes,
        "rs_file_count": len(rs_files),
        "static_file_count": len(static_files),
        "total_loc": total_loc,
        "total_rs_bytes": total_rs_bytes,
        "cargo_lock_sha256": cargo_lock_sha256,
    }


def _safe_join(root: Path, rel: str) -> Path:
    """Safely join a container-supplied relative path under root, rejecting traversal/absolutes."""
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or rel.startswith("/") or "\\" in rel:
        raise ValueError(f"Unsafe relative path in container preamble: {rel!r}")
    root_res = root.resolve()
    target = (root_res / p).resolve()
    if root_res not in target.parents:
        raise ValueError(f"Path escapes reconstruction root: {rel!r}")
    return target


def _reconstruct_workspace_from_binary(
    bin_path: Path,
    dest_dir: Path,
    vendor_dir: Path,
    patch_fn_name: str | None = None,
    patch_fn_src: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, bytes], bytes, int]:
    """Unpack ALL scaffolds + functions directly from a chromatin binary into dest_dir."""
    with open(bin_path, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(
            secs, [".karyon.prov", ".karyon.idx", ".karyon.ast"], phdrs=phdrs
        )
        prov = c3._parse_prov_json(
            c3._pread_exact(fd, sec_map[".karyon.prov"].sh_offset, sec_map[".karyon.prov"].sh_size)
        )
        reader = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
        all_fns = reader.load_all_functions()
        ast_sh = sec_map[".karyon.ast"]
        zdict, data_start, _, _ = c3.pread_kast_dict(fd, ast_sh)

        # Unfold preamble (workspace manifests + file scaffolds)
        pre_off, pre_len = reader.preamble_slice
        pre_bytes, _ = c3.pread_unfold_kast_slice(
            fd, ast_sh, pre_off, pre_len, cached_dict=(zdict, data_start)
        )
        pre_obj = json.loads(pre_bytes.decode("utf-8"))

        # Unfold every function slice (verifying per-slice raw SHA-256!)
        fn_sources: dict[str, bytes] = {}
        for fn in all_fns:
            raw_b, _ = c3.pread_unfold_kast_slice(
                fd,
                ast_sh,
                fn["ast_offset"],
                fn["ast_zstd_len"],
                cached_dict=(zdict, data_start),
                expected_raw_sha256=fn["raw_sha256"],
                expected_raw_len=fn["raw_len"],
            )
            fn_sources[fn["name"]] = raw_b

    # Verify Cargo.lock matches recorded provenance digest
    expected_lock = prov.get("compiler", {}).get("cargo_lock_sha256")
    actual_lock = hashlib.sha256(
        pre_obj["static_files"].get("Cargo.lock", "").encode("utf-8")
    ).hexdigest()
    if expected_lock and actual_lock != expected_lock:
        raise RuntimeError(f"Cargo.lock digest mismatch: {actual_lock} != {expected_lock}")

    # Apply function patch if requested
    patched_fn_rec = None
    if patch_fn_name is not None and patch_fn_src is not None:
        if patch_fn_name not in fn_sources:
            raise KeyError(f"Function not found in container: {patch_fn_name}")
        fn_sources[patch_fn_name] = patch_fn_src.encode("utf-8")
        for fn in all_fns:
            if fn["name"] == patch_fn_name:
                # Re-parse signature + effects for the patched function
                brace = patch_fn_src.find("{")
                sig_src = patch_fn_src[:brace] if brace != -1 else patch_fn_src
                sig_line, params, ret = _parse_sig_metadata(sig_src)
                fn["signature"] = sig_line
                fn["params"] = params
                fn["ret"] = ret
                fn["effects"] = _scan_rust_effects(patch_fn_src)
                fn["micro_tags"] = []  # regenerate micro-tags on pack
                patched_fn_rec = fn
                break

    # Materialize static files (Cargo.toml, Cargo.lock, build.rs, templates) safely under dest_dir
    for rel, content in pre_obj["static_files"].items():
        out_p = _safe_join(dest_dir, rel)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(content, encoding="utf-8")

    # Materialize every .rs file by substituting function markers into each scaffold
    fn_text = {k: v.decode("utf-8") for k, v in fn_sources.items()}
    marker_re = re.compile(r"/\*@KARYON_FN:(.+?)@\*/")
    total_rs_bytes = 0
    for rel, scaffold in pre_obj["scaffolds"].items():
        restored = marker_re.sub(lambda m: fn_text[m.group(1)], scaffold)
        total_rs_bytes += len(restored.encode("utf-8"))
        out_p = _safe_join(dest_dir, rel)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(restored, encoding="utf-8")

    # Write offline .cargo/config.toml pointing at the vendored snapshot
    cargo_cfg = dest_dir / ".cargo" / "config.toml"
    cargo_cfg.parent.mkdir(parents=True, exist_ok=True)
    cargo_cfg.write_text(
        f'[source.crates-io]\nreplace-with = "vendored-sources"\n\n'
        f'[source.vendored-sources]\ndirectory = "{vendor_dir.resolve()}"\n',
        encoding="utf-8",
    )

    return prov, all_fns, fn_sources, pre_bytes, total_rs_bytes


# ---------------------------------------------------------------------------
# CLI Commands
# ---------------------------------------------------------------------------


def cmd_pack(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    ws_dir = Path(args.workspace).resolve()
    bin_in = Path(args.binary).resolve()
    out_elf = Path(args.output).resolve()

    ws = collect_cargo_workspace(ws_dir)
    t_extract = (time.perf_counter() - t0) * 1000.0

    # Prepare base ELF (optionally stripped)
    with tempfile.TemporaryDirectory(prefix="chromatin_cargo_pack_") as td:
        base_elf = Path(td) / "base_elf"
        shutil.copyfile(bin_in, base_elf)
        os.chmod(base_elf, stat.S_IMODE(os.stat(bin_in).st_mode) | 0o755)
        if args.strip:
            subprocess.run(["strip", str(base_elf)], check=True)
        clean_bytes = base_elf.stat().st_size

        fn_dicts: list[dict[str, Any]] = []
        fn_sources: dict[str, bytes] = {}
        for idx, rec in enumerate(ws["functions"]):
            fn_dicts.append(
                {
                    "name": rec["name"],
                    "decl_order": idx,
                    "signature": rec["signature"],
                    "params": rec["params"],
                    "ret": rec["ret"],
                    "effects": rec["effects"],
                    "pre": [],
                    "post": [],
                    "calls_fns": rec["calls_fns"],
                }
            )
            fn_sources[rec["name"]] = rec["source"].encode("utf-8")

        rustc_ver = subprocess.check_output(["rustc", "--version"], text=True).strip()
        cargo_ver = subprocess.check_output(["cargo", "--version"], text=True).strip()
        compiler_info = {
            "rustc": rustc_ver,
            "cargo": cargo_ver,
            "build_cmd": ["cargo", "build", "--release", "--offline", "--locked", "--bin", args.bin_name],
            "stripped": bool(args.strip),
            "effect_mode": "heuristic-rust",
            "cargo_lock_sha256": ws["cargo_lock_sha256"],
            "vendor_snapshot_uri": f"cargo-vendor://cargo-lock/{ws['cargo_lock_sha256']}",
            "workspace_rs_files": ws["rs_file_count"],
            "workspace_loc": ws["total_loc"],
            "workspace_rs_bytes": ws["total_rs_bytes"],
        }

        pack_target = Path(td) / "packed_unsigned" if args.sign_key else out_elf
        res = c3.pack_chromatin_v3_elf(
            base_elf=base_elf,
            out_elf=pack_target,
            module=args.module,
            language="rust",
            functions=fn_dicts,
            fn_sources_by_name=fn_sources,
            profile="raw-bytes",
            preamble_source=ws["preamble_bytes"],
            compiler_info=compiler_info,
            shard_size=args.shard_size,
            use_ast_dict=not args.no_ast_dict,
            ast_dict_size=args.ast_dict_size,
            include_sem=not args.no_sem,
            level=args.level,
            verify_output=True,
        )

        sig_info = None
        if args.sign_key:
            sig_info = c3.sign_chromatin_elf(pack_target, Path(args.sign_key), out_elf)

    total_ms = (time.perf_counter() - t0) * 1000.0
    final_bytes = out_elf.stat().st_size
    delta_bytes = final_bytes - clean_bytes

    out = {
        "ok": True,
        "module": args.module,
        "output": str(out_elf),
        "workspace_stats": {
            "rs_files": ws["rs_file_count"],
            "static_files": ws["static_file_count"],
            "loc": ws["total_loc"],
            "rs_raw_bytes": ws["total_rs_bytes"],
            "functions_indexed": len(fn_dicts),
            "call_graph_edges": sum(len(f["calls_fns"]) for f in fn_dicts),
        },
        "sizes": {
            "input_elf_bytes": bin_in.stat().st_size,
            "clean_base_elf_bytes": clean_bytes,
            "final_chromatin_elf_bytes": final_bytes,
            "container_overhead_bytes": delta_bytes,
            "container_overhead_pct": round(100.0 * delta_bytes / clean_bytes, 2),
            "idx_bytes": res["idx_bytes"],
            "idx_dir_bytes": res["idx_dir_bytes"],
            "idx_sym_fuse_bytes": res["idx_sym_fuse_bytes"],
            "idx_tag_fuse_bytes": res["idx_tag_fuse_bytes"],
            "idx_shards_bytes": res["idx_shards_bytes"],
            "ast_bytes": res["ast_section_bytes"],
            "ast_plain_zstd_bytes": res["ast_plain_zstd_bytes"],
            "ast_dict_zstd_bytes": res["ast_dict_zstd_bytes"],
            "sem_bytes": res["sem_bytes"],
            "prov_bytes": res["prov_bytes"],
        },
        "merkle_root": res["merkle_root"],
        "signed": bool(sig_info),
        "key_id": sig_info["key_id"] if sig_info else None,
        "timings_ms": {
            "extract_rust_ms": round(t_extract, 2),
            "total_pack_ms": round(total_ms, 2),
        },
    }
    print(json.dumps(out, indent=2))


def cmd_verify(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    res = c3.verify_chromatin_elf(
        Path(args.binary),
        pubkey_path=Path(args.pubkey) if args.pubkey else None,
        strict_sem=True,
    )
    res["verify_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    print(json.dumps(res, indent=2))


def cmd_lookup(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    with open(args.binary, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(secs, [".karyon.idx"], phdrs=phdrs)
        reader = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
        t_init = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        fn = reader.lookup_name(args.symbol)
        t_lookup = (time.perf_counter() - t1) * 1000.0
    print(
        json.dumps(
            {
                "found": fn is not None,
                "symbol": args.symbol,
                "shards_total": len(reader.shards),
                "shards_decompressed": reader.shards_decompressed,
                "idx_bytes_read": reader.bytes_read,
                "init_ms": round(t_init, 3),
                "lookup_ms": round(t_lookup, 3),
                "record": fn,
            },
            indent=2,
        )
    )


def cmd_scope(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    with open(args.binary, "rb", buffering=0) as fp:
        fd = fp.fileno()
        _, secs, phdrs, _ = c3.read_elf64_headers(fd)
        sec_map = c3._sections_by_unique_name(secs, [".karyon.idx"], phdrs=phdrs)
        reader = c3.KidxV3Reader(fd, sec_map[".karyon.idx"])
        root, nbrs = reader.scope_neighborhood(args.symbol, depth=args.depth)
        id_to_name = {f["fn_id"]: f["name"] for f in nbrs}
    elapsed = (time.perf_counter() - t0) * 1000.0

    lines = [
        f"(idx-rust {reader.module} #{reader.merkle_root[:12]} "
        f"(scope {root['name']} depth={args.depth} shown={len(nbrs)}/{reader.header.num_fns}_fns "
        f"shards={reader.shards_decompressed}/{len(reader.shards)}))"
    ]
    for fn in nbrs:
        eff_s = "(" + " ".join(fn["effects"]) + ")"
        calls = [id_to_name[cid] for cid in fn["calls_fn_ids"] if cid in id_to_name]
        callers = [id_to_name[cid] for cid in fn["callers_fn_ids"] if cid in id_to_name]
        extra = ""
        if calls:
            extra += f" (calls {' '.join(calls[:8])})"
        if callers:
            extra += f" (callers {' '.join(callers[:8])})"
        lines.append(f"  (sig {fn['name']} {fn['signature']} {eff_s}{extra} #{fn['hash'][:8]})")
    lines.append(")")
    agent_text = "\n".join(lines)
    if args.agent:
        print(agent_text)
    else:
        print(
            json.dumps(
                {
                    "root": root["name"],
                    "depth": args.depth,
                    "shown_fns": len(nbrs),
                    "total_fns": reader.header.num_fns,
                    "shards_decompressed": reader.shards_decompressed,
                    "shards_total": len(reader.shards),
                    "idx_bytes_read": reader.bytes_read,
                    "elapsed_ms": round(elapsed, 3),
                    "agent_view": agent_text,
                },
                indent=2,
            )
        )


def cmd_search(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    res = c3.search_chromatin_elf(Path(args.binary), args.query, top_k=args.top_k)
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    print(json.dumps(res, indent=2))


def cmd_unfold(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    res = c3.unfold_chromatin_elf(Path(args.binary), args.symbol)
    res["elapsed_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
    print(json.dumps(res, indent=2))


def cmd_patch(args: argparse.Namespace) -> None:
    t0 = time.perf_counter()
    bin_in = Path(args.binary).resolve()
    patch_src = Path(args.patch_file).read_text(encoding="utf-8").strip()
    vendor_dir = Path(args.vendor).resolve()
    out_elf = Path(args.output).resolve()

    # Security gate: require trusted input verification before unpacking/rebuilding
    # (Cargo builds execute build.rs and proc-macros, so untrusted binaries MUST NOT be rebuilt).
    if args.verify_pubkey:
        c3.verify_chromatin_elf(bin_in, pubkey_path=Path(args.verify_pubkey), strict_sem=False)
    elif args.trust_unsigned_input:
        c3.verify_chromatin_elf(bin_in, pubkey_path=None, strict_sem=False)
    else:
        raise SystemExit(
            "Refusing to rebuild unauthenticated input binary. "
            "Pass --verify-pubkey <pub.pem> (recommended) or --trust-unsigned-input for local research artifacts."
        )

    if not re.match(r"^[A-Za-z0-9_.-]+$", args.bin_name):
        raise SystemExit(f"Invalid --bin-name: {args.bin_name!r}")

    with tempfile.TemporaryDirectory(prefix="chromatin_cargo_patch_") as td:
        td_p = Path(td)
        ws_dir = td_p / "workspace"
        ws_dir.mkdir()

        t_rec0 = time.perf_counter()
        prov, all_fns, fn_sources, pre_bytes, updated_rs_bytes = _reconstruct_workspace_from_binary(
            bin_in, ws_dir, vendor_dir, patch_fn_name=args.symbol, patch_fn_src=patch_src
        )
        t_reconstruct = (time.perf_counter() - t_rec0) * 1000.0

        # Always run the fixed local Cargo offline release command — NEVER execute untrusted
        # build_cmd strings from the input artifact's unsigned provenance section.
        t_build0 = time.perf_counter()
        build_cmd = ["cargo", "build", "--release", "--offline", "--locked", "--bin", args.bin_name]
        env = os.environ.copy()
        proc = subprocess.run(
            build_cmd,
            cwd=str(ws_dir),
            env=env,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            print(proc.stdout, file=sys.stderr)
            print(proc.stderr, file=sys.stderr)
            raise SystemExit(proc.returncode)
        t_build = (time.perf_counter() - t_build0) * 1000.0

        built_bin = ws_dir / "target" / "release" / args.bin_name
        base_elf = td_p / "rebuilt_base"
        shutil.copyfile(built_bin, base_elf)
        os.chmod(base_elf, 0o755)
        if prov.get("compiler", {}).get("stripped", True):
            subprocess.run(["strip", str(base_elf)], check=True)

        # Re-extract fresh workspace metadata (refreshes call edges, counts, and raw bytes!)
        fresh_ws = collect_cargo_workspace(ws_dir)
        fn_dicts: list[dict[str, Any]] = []
        fresh_sources: dict[str, bytes] = {}
        for idx, rec in enumerate(fresh_ws["functions"]):
            fn_dicts.append(
                {
                    "name": rec["name"],
                    "decl_order": idx,
                    "signature": rec["signature"],
                    "params": rec["params"],
                    "ret": rec["ret"],
                    "effects": rec["effects"],
                    "pre": [],
                    "post": [],
                    "calls_fns": rec["calls_fns"],
                }
            )
            fresh_sources[rec["name"]] = rec["source"].encode("utf-8")

        updated_compiler = dict(prov.get("compiler", {}))
        updated_compiler["workspace_rs_bytes"] = updated_rs_bytes
        updated_compiler["workspace_loc"] = fresh_ws["total_loc"]

        t_pack0 = time.perf_counter()
        pack_target = td_p / "repacked_unsigned" if args.sign_key else out_elf
        res = c3.pack_chromatin_v3_elf(
            base_elf=base_elf,
            out_elf=pack_target,
            module=prov["module"],
            language="rust",
            functions=fn_dicts,
            fn_sources_by_name=fresh_sources,
            profile="raw-bytes",
            preamble_source=fresh_ws["preamble_bytes"],
            compiler_info=updated_compiler,
            shard_size=prov.get("shard_size", 64),
            use_ast_dict=bool(prov.get("ast_dict_used", True)),
            ast_dict_size=16384,
            include_sem=True,
            level=12,
            verify_output=True,
        )
        sig_info = None
        if args.sign_key:
            sig_info = c3.sign_chromatin_elf(pack_target, Path(args.sign_key), out_elf)
        t_pack = (time.perf_counter() - t_pack0) * 1000.0

    total_ms = (time.perf_counter() - t0) * 1000.0
    print(
        json.dumps(
            {
                "ok": True,
                "patched_symbol": args.symbol,
                "output": str(out_elf),
                "old_merkle_root": prov["merkle_root"],
                "new_merkle_root": res["merkle_root"],
                "signed": bool(sig_info),
                "key_id": sig_info["key_id"] if sig_info else None,
                "sizes": {
                    "final_elf_bytes": out_elf.stat().st_size,
                    "idx_bytes": res["idx_bytes"],
                    "ast_bytes": res["ast_section_bytes"],
                    "sem_bytes": res["sem_bytes"],
                    "prov_bytes": res["prov_bytes"],
                },
                "timings_ms": {
                    "reconstruct_ms": round(t_reconstruct, 2),
                    "cargo_release_build_ms": round(t_build, 2),
                    "repack_sign_ms": round(t_pack, 2),
                    "total_ms": round(total_ms, 2),
                },
            },
            indent=2,
        )
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Multi-Crate Rust Chromatin Container Toolchain (Format 2.3)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack")
    p_pack.add_argument("workspace")
    p_pack.add_argument("--binary", required=True)
    p_pack.add_argument("-o", "--output", required=True)
    p_pack.add_argument("--module", default="ripgrep")
    p_pack.add_argument("--bin-name", default="rg")
    p_pack.add_argument("--strip", action="store_true")
    p_pack.add_argument("--sign-key", default=None)
    p_pack.add_argument("--shard-size", type=int, default=64)
    p_pack.add_argument("--ast-dict-size", type=int, default=16384)
    p_pack.add_argument("--no-ast-dict", action="store_true")
    p_pack.add_argument("--no-sem", action="store_true")
    p_pack.add_argument("--level", type=int, default=12)
    p_pack.set_defaults(func=cmd_pack)

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("binary")
    p_ver.add_argument("--pubkey", default=None)
    p_ver.set_defaults(func=cmd_verify)

    p_lk = sub.add_parser("lookup")
    p_lk.add_argument("binary")
    p_lk.add_argument("symbol")
    p_lk.set_defaults(func=cmd_lookup)

    p_sc = sub.add_parser("scope")
    p_sc.add_argument("binary")
    p_sc.add_argument("symbol")
    p_sc.add_argument("--depth", type=int, default=1)
    p_sc.add_argument("--agent", action="store_true")
    p_sc.set_defaults(func=cmd_scope)

    p_sr = sub.add_parser("search")
    p_sr.add_argument("binary")
    p_sr.add_argument("query")
    p_sr.add_argument("--top-k", type=int, default=5)
    p_sr.set_defaults(func=cmd_search)

    p_uf = sub.add_parser("unfold")
    p_uf.add_argument("binary")
    p_uf.add_argument("symbol")
    p_uf.set_defaults(func=cmd_unfold)

    p_pt = sub.add_parser("patch")
    p_pt.add_argument("binary")
    p_pt.add_argument("symbol")
    p_pt.add_argument("patch_file")
    p_pt.add_argument("-o", "--output", required=True)
    p_pt.add_argument("--vendor", required=True)
    p_pt.add_argument("--bin-name", default="rg")
    p_pt.add_argument("--verify-pubkey", default=None, help="Verify input Ed25519 signature before rebuilding")
    p_pt.add_argument("--trust-unsigned-input", action="store_true", help="Explicitly allow rebuilding a trusted unsigned local artifact")
    p_pt.add_argument("--sign-key", default=None)
    p_pt.set_defaults(func=cmd_patch)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
