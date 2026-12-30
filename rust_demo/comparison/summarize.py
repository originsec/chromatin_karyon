"""Audit the saved model turns and report aggregate usage."""

import json
from statistics import median

from agent import HERE, TASKS, catalog, prepare


def decode(reply):
    try:
        return json.loads(reply)
    except json.JSONDecodeError:
        return {}


choices = catalog(prepare())
for source in ("pilot", "controlled", "bounded"):
    rows = [
        json.loads(s) for s in (HERE / (source + ".jsonl")).read_text().splitlines()
    ]
    for arm in sorted({r["arm"] for r in rows}):
        runs = [r for r in rows if r["arm"] == arm]
        assert sorted(r["task"] for r in runs) == list(range(len(TASKS)))
        for r in runs:
            _, name, old, new = TASKS[r["task"]]
            original = choices[name]["source"]
            assert r["input"] + r["output"] == sum(
                t["usage"]["total_tokens"] for t in r["turns"]
            )
            actions = [decode(t["reply"]) for t in r["turns"]]
            if source != "pilot":
                assert len(actions) == 2 and actions[0]["action"] == "read"
            last = actions[-1]
            ok = (
                last.get("action") == "edit"
                and last["name"] == name
                and any(a.get("name") == name for a in actions[:-1])
                and original.count(last["old"]) == 1
                and original.replace(last["old"], last["new"])
                == original.replace(old, new)
            )
            assert ok == r["passed"]
        print(
            source,
            arm,
            "passed",
            [r["task"] for r in runs if r["passed"]],
            "inputs",
            sum(r["input"] for r in runs),
            "outputs",
            sum(r["output"] for r in runs),
            "total",
            sum(r["input"] + r["output"] for r in runs),
            "median seconds",
            median(r["seconds"] for r in runs),
        )
