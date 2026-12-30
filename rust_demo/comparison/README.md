# Comparing ripgrep retrieval methods

The study uses ripgrep 496a9db8afade4e21334133af92fabff15f7cf4e. It needs the same fixture as ../ripgrep_bench, with a trusted public key at keys/pub_pub.pem, the signed out/rg_chromatin binary, ripgrep/ checkout and vendor/ snapshot. Set CHROMATIN_RIPGREP_ROOT to the absolute path of that directory. The runs here used Python 3.14.10, NumPy, OpenSSL, rg 16.0.0 and Rust 1.97.1 on Linux. Use a fresh copy of this directory for reruns so the checked-in results are preserved.

## Storage and latency

Run `python3 compare.py`. It verifies the input, creates .work/source.zstpack, checks all archive members and function spans, and produces retrieval.json. Each file is one Zstandard frame at level 12. The final frame holds a JSON file directory and a function-to-file mapping with start and end character positions. A little-endian 64-bit trailer contains the compressed index length. The archive has no call graph, per-function hashes, search cache or provenance. Sizes compare the complete archive with the increase over the stripped executable.

The latency sample uses seed 2027. Each timed call opens the file and initializes the reader. The 300 paired observations exclude ten warm-ups. The 95th percentile is the 285th sorted observation. The file cache was warm. There is no cache eviction or CPU isolation. A reader may benefit from repeated use of the same file. The container validates each retrieved slice, whereas the archive reader only decompresses and slices. Source equivalence checks run outside the timer.

## Agent runs

Start a local llama.cpp b12632 server with the ggml-org Gemma 4 E4B IT Q4_K_M weights. The original command used the following options.

```sh
llama-server -m gemma-4-E4B-it-Q4_K_M.gguf --host 127.0.0.1 --port 18439 -np 1 -c 8192 -ngl 99 --device Vulkan0 --reasoning off
```

Run these commands serially in a fresh copy without the saved JSONL files.

```sh
python3 agent.py --pilot
python3 agent.py
python3 agent.py --bounded
```

The pilot allowed up to three reads and one edit. Nine of 18 trials attempted an immediate edit. Empty or incomplete responses and edits without a read failed. The controlled protocol constrains the first turn to a read and the second to an edit. It also requests enable_thinking=false. The checkout tool uses a known file path and rg -A48. The archive and container tools resolve a qualified name. All use the same shortlist. The follow-up bounded checkout condition uses a multiline rg expression matching a top-level closing brace. This is specific to the nine candidate functions. All nine excerpts were checked for equality before those runs. The fourth condition was run separately.

The task text, reference edits, prompts, tool definitions and generation parameters are in agent.py. The server sees only the task, candidate names, model replies and retrieved text. Each session starts from a new prompt. No model output is passed to a shell. The logs preserve replies and server usage per turn, including partial responses. Times include inference and local tool calls, excluding model startup, preparation, scoring builds and validation. Each run uses one unscored warm-up. Model-generated source is evaluated by exact resulting function equality, which can reject other valid solutions.

## Verification

Run `python3 summarize.py` against the saved logs and fixture to check scores, usage and task coverage. Run `python3 validate.py` to reconstruct the signed workspace and build each of the six reference patches separately with Cargo offline. This writes checks.json. The changed output indices correspond to short version, long version, PCRE2 version, plain statistics, implicit empty-directory search, and an ordinary search, starting at zero. The validator also checks a JSON summary. Builds share a local debug target directory. Tests use the reference patches because every passing proposal produces exactly the reference function. Failed proposals are never built.
