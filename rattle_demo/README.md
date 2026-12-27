# Proof-and-Genome-Carrying ELF64 Binaries: Karyon + Anthropic's Rattle/AnTT (`rattle_demo/`)

This experiment extends Karyon's non-`ALLOC` ELF64 container with a fourth section (`.karyon.proof`) to pair Karyon's chromatin lazy-unfolding architecture with **Anthropic's real `AnTT` proof assistant** (compiled directly from `github.com/anthropics/rattle`).

## 4-Section Non-`ALLOC` ELF64 Layout (`format: "2.1-rattle"`)

| Section | Size (`metrics.rt`) | Flags | Purpose |
|---|---:|---|---|
| `.karyon.idx` | 1,530 B | Non-`ALLOC`, `readonly` | Rattle signatures, `#[total]`, `requires`, `ensures`, `panics_only_if`, hashes, and byte slices into `.karyon.ast` & `.karyon.proof` |
| `.karyon.ast` | 636 B (`zstd -12`) | Non-`ALLOC`, `readonly` | Per-function Rattle `.rt` source slices (`unfold score_item`: 123 / 636 B) |
| `.karyon.proof` | 310 B (`zstd -12`) | Non-`ALLOC`, `readonly` | Per-module AnTT `.antt` specification & proof slices (`Lib.antt`: 310 B) |
| `.karyon.prov` | 785 B | Non-`ALLOC`, `readonly` | `SHF_ALLOC` SHA-256 digest, AST + Proof Merkle roots, and AnTT check verdict |

Total disk delta on a `4,353,656 B` statically linked native executable: **`+2,728 B` (`0.06%`)**.

## Observed End-to-End Flow (`rattle_experiment_results.json`)

1. **Proof-gated build (`v1`):** Anthropic's real `antt check` verified `specs/Lib.antt` (`score_zero` and `sum_window_10 : sum_window 10 ≡ 110`) in **`273.27 ms`**, compiled native `x86_64`, packed all 4 non-`ALLOC` sections, and ran `./metrics_rattle_v1` → **`110`**.
2. **Chromatin `inspect --agent`:** Unbuffered `os.pread` read only `.karyon.idx` + `.karyon.prov` in **`0.144 ms`** (without touching `.text`, `.karyon.ast`, or `.karyon.proof`), rendering all signatures, contracts, and proof hashes in a single compact view.
3. **Standalone proof re-verification from binary (`verify --recheck-proofs`):** With zero source files on disk, extracted `.karyon.proof` and re-ran Anthropic's `antt check` kernel directly from the binary in **`264.57 ms`** (`"ok": true`).
4. **Proof-gated patch rejection:** Attempting to patch `score_item` from `x * 2` to `x * x` while leaving `sum_window 10 ≡ 110` caused Anthropic's real `antt` kernel to **reject the rebuild (exit 1)** with:
   `TypeMismatch: in sum_window_10: expected Path ℕ 385 110, found Path ℕ 385 385`.
5. **Verified proof-carrying rebuild (`v2`):** Supplying the updated proof (`sum_window 10 ≡ 385`) passed `antt check` in **`270.79 ms`**, rebuilt & verified `metrics_rattle_v2` (`recheck: 273.38 ms`), and printed **`385`**.

## Explicit Scope Note
Bootstrapping Anthropic's full 5-stage self-hosted `rattle` compiler from source requires 4–6 hours on 12 cores and 32 GiB RAM. Therefore, `karyon_rattle.py` runs Anthropic's **real compiled `antt` binary** (`antt/target/release/antt`) to check `.antt` specifications and proofs, while lowering contract-stripped `.rt` bodies through `rustc -C opt-level=3 -C target-cpu=native` for native `x86_64` codegen. As a result, `.antt` theorems are genuinely machine-checked by AnTT, whereas end-to-end MIR-to-`x86_64` refinement proofs require the full bootstrapped Rattle backend.
