"""Matched retrieval and local model experiments on the signed ripgrep fixture."""

import hashlib
import json
import os
import random
import statistics as st
import struct
import subprocess as sp
import sys
import time
from pathlib import Path

from compression import zstd

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1])]
import chromatin_cargo as cc
from chromatin_scale import chromatin_v3 as c3

ROOT = Path(os.environ["CHROMATIN_RIPGREP_ROOT"]).resolve()
BIN = ROOT / "out/rg_chromatin"
SRC = ROOT / "ripgrep"
WORK = HERE / ".work"
WORK.mkdir(exist_ok=True)
ARCH = WORK / "source.zstpack"
clock = time.perf_counter
ARMS = ["checkout", "archive", "container"]


def prepare():
    sp.run(
        [
            sys.executable,
            HERE.parent / "chromatin_cargo.py",
            "verify",
            BIN,
            "--pubkey",
            ROOT / "keys/pub_pub.pem",
        ],
        check=True,
        stdout=sp.DEVNULL,
    )
    ws = cc.collect_cargo_workspace(SRC)
    pre = json.loads(ws["preamble_bytes"])
    files = {
        **pre["static_files"],
        **{f: (SRC / f).read_text() for f in pre["scaffolds"]},
    }
    records = {r["name"]: r for r in ws["functions"]}
    assert len(records) == 2854
    with ARCH.open("wb") as out:
        directory = {}
        for path, text in sorted(files.items()):
            frame = zstd.compress(text.encode(), level=12)
            directory[path] = [out.tell(), len(frame)]
            out.write(frame)
        spans = {
            n: [r["file"], r["span_start"], r["span_end"]] for n, r in records.items()
        }
        index = zstd.compress(
            json.dumps([directory, spans], separators=(",", ":")).encode(), level=12
        )
        out.write(index)
        out.write(struct.pack("<Q", len(index)))
    with ARCH.open("rb") as f:
        paths, spans = open_index(f)
        assert {p: member(f, pair) for p, pair in paths.items()} == files
        for n, (path, a, b) in spans.items():
            assert files[path][a:b] == records[n]["source"]
    return records


def open_index(f):
    f.seek(-8, 2)
    (size,) = struct.unpack("<Q", f.read(8))
    f.seek(-8 - size, 2)
    return json.loads(zstd.decompress(f.read(size)))


def member(f, pair):
    offset, size = pair
    f.seek(offset)
    return zstd.decompress(f.read(size)).decode()


def archive_read(name):
    with ARCH.open("rb") as f:
        paths, spans = open_index(f)
        path, start, end = spans[name]
        return member(f, paths[path])[start:end]


def container_read(name):
    return c3.unfold_chromatin_elf(BIN, name)["source"]


def benchmark(records):
    rng = random.Random(2027)
    pairs = [("archive", archive_read), ("container", container_read)]
    names = rng.sample(sorted(records), 310)
    rows = []
    for i, name in enumerate(names):
        row = {"symbol": name}
        rng.shuffle(pairs)
        for arm, read in pairs:
            start = clock()
            text = read(name)
            row[arm] = round(1000 * (clock() - start), 6)
            assert text == records[name]["source"], name
        if i >= 10:
            rows.append(row)
    with ARCH.open("rb") as f:
        paths, _spans = open_index(f)
        header = ARCH.stat().st_size - sum(x[1] for x in paths.values())
    data = {
        "files": len(paths),
        "archive_bytes": ARCH.stat().st_size,
        "index_bytes": header,
        "sha256": hashlib.file_digest(BIN.open("rb"), "sha256").hexdigest(),
        "trials_ms": rows,
    }
    for arm, _ in pairs:
        values = [r[arm] for r in rows]
        data[arm] = {"median": st.median(values), "p95": sorted(values)[284]}
    print({k: v for k, v in data.items() if k != "trials_ms"})
    (HERE / "retrieval.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    records = prepare()
    print(
        [
            (r["name"], len(r["source"]))
            for r in records.values()
            if r["short_name"]
            in (
                "generate_short",
                "generate_long",
                "sign",
                "print_stats",
                "eprint_nothing_searched",
                "generate_pcre2",
                "generate_digits",
                "features",
                "suggest_text",
            )
        ]
    )
    benchmark(records)
