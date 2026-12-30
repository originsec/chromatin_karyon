"""Check the six reference patches independently, using the offline workspace."""

import json
import os
import subprocess as sp
import tempfile
from pathlib import Path

from agent import TASKS, catalog, prepare
from compare import BIN, HERE, ROOT, WORK, cc


def build(root):
    sp.run(
        ["cargo", "build", "--quiet", "--offline", "--locked", "--bin", "rg"],
        cwd=root,
        env={
            **os.environ,
            "GIT_CEILING_DIRECTORIES": str(WORK),
            "CARGO_TARGET_DIR": str(WORK / "target"),
        },
        check=True,
    )
    return WORK / "target/debug/rg"


def probe(exe, root):
    def rg(*args, cwd=root):
        r = sp.run(
            [exe, "--no-config", *args],
            cwd=cwd,
            stdin=sp.DEVNULL,
            text=True,
            capture_output=True,
            check=False,
        )
        return [r.returncode, r.stdout, r.stderr]

    stats = rg("--stats", "needle", "input.txt")
    stats[1] = stats[1].splitlines()[:-2]
    report = rg("--json", "needle", "input.txt")
    summary = json.loads(report[1].splitlines()[-1])
    assert summary["type"] == "summary" and summary["data"]["stats"]["matches"] == 1
    return [
        rg("-V"),
        rg("--version"),
        rg("--pcre2-version"),
        stats,
        rg("needle", cwd=root / "empty"),
        rg("needle", "input.txt"),
    ]


def main():
    choices = catalog(prepare())
    checks = []
    with tempfile.TemporaryDirectory(dir=WORK) as d:
        root = WORK / Path(d)
        cc._reconstruct_workspace_from_binary(BIN, root, ROOT / "vendor")
        (root / "input.txt").write_text("needle\nhay\n")
        (root / "empty").mkdir()
        base = probe(build(root), root)
        assert base[-1] == [0, "needle\n", ""]
        for i, (_, name, a, b) in enumerate(TASKS):
            r = choices[name]
            path = root / r["file"]
            text = path.read_text()
            assert text.count(r["source"]) == 1 and r["source"].count(a) == 1
            path.write_text(text.replace(r["source"], r["source"].replace(a, b)))
            result = probe(build(root), root)
            path.write_text(text)
            assert result[-1] == base[-1]
            assert [x[0] for x in result] == [x[0] for x in base]
            changed = [j for j in range(6) if result[j] != base[j]]
            assert changed == [[0, 1], [1], [1, 2], [1], [3], [4]][i], (i, base, result)
            if i == 0:
                assert result[0][1].startswith("rg-local ")
            elif i == 1:
                assert result[1][1] == base[1][1].replace(a, b)
            elif i == 2:
                assert b in str(result[2]) and a not in str(result[2])
            elif i == 3:
                assert "features:~pcre2" in result[1][1]
            elif i == 4:
                assert "1 files scanned" in result[3][1]
            elif i == 5:
                assert b in result[4][2]
            checks.append({"task": i, "changed": changed, "passed": True})
            print(checks[-1], flush=True)
    (HERE / "checks.json").write_text(json.dumps(checks, indent=2) + "\n")


if __name__ == "__main__":
    main()
