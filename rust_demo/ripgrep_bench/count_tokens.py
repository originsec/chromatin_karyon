#!/usr/bin/env python3
"""Measure exact literal unchunked BPE token counts via llama-tokenize (--no-escape --no-parse-special --no-bos)."""

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ROOT = Path(os.environ.get("CHROMATIN_RIPGREP_ROOT", str(Path.cwd())))
TOK_DIR = ROOT / "out" / "token_inputs"
LLAMA_TOKENIZE = os.environ.get("LLAMA_TOKENIZE", "llama-tokenize")
MODEL = os.environ.get("BPE_GGUF_MODEL", "model.gguf")


def count_file_tokens(path: Path) -> int:
    proc = subprocess.run(
        [
            LLAMA_TOKENIZE,
            "-m", MODEL,
            "--ids",
            "--no-bos",
            "--no-escape",
            "--no-parse-special",
            "-f", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    for ln in reversed(proc.stdout.splitlines()):
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            inner = s[1:-1].strip()
            return 0 if not inner else (inner.count(",") + 1)
    raise RuntimeError(f"Failed to parse tokens for {path}")


def main() -> None:
    targets = [
        ("scoped_version.txt", TOK_DIR / "scoped_version.txt"),
        ("unfolded_version.txt", TOK_DIR / "unfolded_version.txt"),
        ("scoped_searcher.txt", TOK_DIR / "scoped_searcher.txt"),
        ("unfolded_searcher.txt", TOK_DIR / "unfolded_searcher.txt"),
        ("full_source.rs", TOK_DIR / "full_source.rs"),
        ("disassembly.txt", TOK_DIR / "disassembly.txt"),
        ("CONTAINER_SPEC.md", REPO_ROOT / "CONTAINER_SPEC.md"),
        ("SPEC.md", REPO_ROOT / "SPEC.md"),
    ]
    counts = {}
    for name, p in targets:
        toks = count_file_tokens(p)
        counts[name] = {"bytes": p.stat().st_size, "bpe_tokens": toks}
        print(f"{name:24s}  bytes={p.stat().st_size:10,d}  bpe_tokens={toks:10,d}", flush=True)

    bench_path = ROOT / "out" / "benchmark_results.json"
    bench = json.loads(bench_path.read_text(encoding="utf-8"))
    bench["bpe_tokens_literal"] = counts
    bench["token_savings"] = {
        "version_scope_plus_unfold_tokens": counts["scoped_version.txt"]["bpe_tokens"]
        + counts["unfolded_version.txt"]["bpe_tokens"],
        "searcher_scope_plus_unfold_tokens": counts["scoped_searcher.txt"]["bpe_tokens"]
        + counts["unfolded_searcher.txt"]["bpe_tokens"],
        "version_vs_full_source_x": round(
            counts["full_source.rs"]["bpe_tokens"]
            / (counts["scoped_version.txt"]["bpe_tokens"] + counts["unfolded_version.txt"]["bpe_tokens"]),
            1,
        ),
        "version_vs_disasm_x": round(
            counts["disassembly.txt"]["bpe_tokens"]
            / (counts["scoped_version.txt"]["bpe_tokens"] + counts["unfolded_version.txt"]["bpe_tokens"]),
            1,
        ),
        "searcher_vs_full_source_x": round(
            counts["full_source.rs"]["bpe_tokens"]
            / (counts["scoped_searcher.txt"]["bpe_tokens"] + counts["unfolded_searcher.txt"]["bpe_tokens"]),
            1,
        ),
        "searcher_vs_disasm_x": round(
            counts["disassembly.txt"]["bpe_tokens"]
            / (counts["scoped_searcher.txt"]["bpe_tokens"] + counts["unfolded_searcher.txt"]["bpe_tokens"]),
            1,
        ),
    }
    bench_path.write_text(json.dumps(bench, indent=2), encoding="utf-8")
    print("\nSAVINGS:", json.dumps(bench["token_savings"], indent=2))


if __name__ == "__main__":
    main()
