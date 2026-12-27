#!/usr/bin/env python3
"""Compute REAL BPE token counts for all texts in token_inputs.json via local llama-tokenize (GGUF BPE)."""

import ast
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent
IN_JSON = ROOT / "token_inputs.json"
BENCH_JSON = ROOT / "benchmark_results.json"

LLAMA_TOKENIZE = "/home/depmod/research/inkling-2-mini/llama-b12632/llama-tokenize"
MODEL = "/home/depmod/ecohuman-local/models/humanizer-mini-14b-Q4_K_M.gguf"


def count_bpe_tokens(text: str, tmp_file: Path) -> int:
    tmp_file.write_text(text, encoding="utf-8")
    proc = subprocess.run(
        [LLAMA_TOKENIZE, "-m", MODEL, "--ids", "--no-bos", "-f", str(tmp_file)],
        capture_output=True,
        text=True,
        check=True,
    )
    for ln in reversed(proc.stdout.splitlines()):
        ln = ln.strip()
        if ln.startswith("[") and ln.endswith("]"):
            ids = ast.literal_eval(ln)
            return len(ids)
    raise RuntimeError(f"Could not parse token IDs from llama-tokenize output: {proc.stdout[-200:]}")


def main() -> None:
    corpus: dict[str, str] = json.loads(IN_JSON.read_text(encoding="utf-8"))
    counts: dict[str, dict[str, int]] = {}
    with tempfile.TemporaryDirectory() as td:
        tmp_f = Path(td) / "in.txt"
        for k, txt in corpus.items():
            toks = count_bpe_tokens(txt, tmp_f)
            counts[k] = {"chars": len(txt), "bpe_tokens": toks}
            print(f"  {k:36s} chars={len(txt):6d}  bpe_tokens={toks:6d}")

    bench = json.loads(BENCH_JSON.read_text(encoding="utf-8"))
    bench["tokenizer"] = {
        "tool": "llama-tokenize (llama.cpp b12632)",
        "model_vocab": "humanizer-mini-14b-Q4_K_M.gguf (128K BPE)",
        "counts": counts,
    }
    BENCH_JSON.write_text(json.dumps(bench, indent=2), encoding="utf-8")
    print(f"\nMerged exact BPE token counts into {BENCH_JSON}")


if __name__ == "__main__":
    main()
