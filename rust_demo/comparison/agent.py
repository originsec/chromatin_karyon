"""One interactive session per task and arm. No generated code is executed here."""

import itertools
import json
import random
import subprocess
import sys
import urllib.request

from compare import ARMS, HERE, SRC, archive_read, clock, container_read, prepare

PILOT = "--pilot" in sys.argv

# Each reference edit is withheld from the model. Score by resulting source.
TASKS = [
    (
        "In the short version banner replace the product name ripgrep with rg-local. Keep the version digits.",
        "generate_short",
        "ripgrep {digits}",
        "rg-local {digits}",
    ),
    (
        "In the long version output change the label features: to capabilities: and preserve its values.",
        "generate_long",
        "features:",
        "capabilities:",
    ),
    (
        "In the message for a build without PCRE2, replace 'not available' with 'disabled'.",
        "generate_pcre2",
        "not available",
        "disabled",
    ),
    (
        "Change the disabled feature marker from a minus to a tilde. Keep the enabled marker unchanged.",
        "sign",
        '"-"',
        '"~"',
    ),
    (
        "In plain text statistics change 'files searched' to 'files scanned'. Preserve JSON output.",
        "print_stats",
        "files searched",
        "files scanned",
    ),
    (
        "Start the warning for an empty search with 'No input files were searched' instead of 'No files were searched'.",
        "eprint_nothing_searched",
        "No files were searched",
        "No input files were searched",
    ),
]
NAMES = [
    "generate_digits",
    "generate_long",
    "generate_pcre2",
    "generate_short",
    "features",
    "sign",
    "print_stats",
    "eprint_nothing_searched",
    "suggest_text",
]
PROMPT = """Edit ripgrep. Use a read action to inspect a function by its short name. You may read up to three times. Then submit one edit on a function you read. Use exact unique substrings old and new (no diff markers). For read, leave old and new empty. Return only the JSON action.
Available functions: """ + ", ".join(NAMES)
if not PILOT:
    PROMPT = PROMPT.replace("You may read up to three times.", "Read exactly once.")
SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["read", "edit"]},
        "name": {"type": "string", "enum": NAMES},
        "old": {"type": "string"},
        "new": {"type": "string"},
    },
    "required": ["action", "name", "old", "new"],
    "additionalProperties": False,
}


def ask(messages, required=None):
    body = {
        "messages": messages,
        "temperature": 0,
        "seed": 2027,
        "max_tokens": 200,
        "cache_prompt": False,
        "json_schema": SCHEMA,
    }
    if required:
        body["chat_template_kwargs"] = {"enable_thinking": False}
        body["json_schema"] = dict(
            SCHEMA,
            properties=dict(
                SCHEMA["properties"], action={"type": "string", "enum": [required]}
            ),
        )
    req = urllib.request.Request(
        "http://127.0.0.1:18439/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        r = json.load(response)
    return r["choices"][0]["message"]["content"], r["usage"]


def catalog(records):
    choices = [
        r
        for r in records.values()
        if r["short_name"] in NAMES
        and r["name"].startswith(
            ("core::flags::doc::version::", "core::main::", "core::flags::hiargs::")
        )
    ]
    assert len(choices) == len(NAMES)
    return {r["short_name"]: r for r in choices}


def read(arm, r):
    if arm == "bounded":
        # Valid only for these top-level functions, whose closing braces start in column one.
        return subprocess.check_output(
            [
                "rg",
                "--no-config",
                "-U",
                "-m1",
                r"(?s)^[^\n]*\bfn " + r["short_name"] + r"\b.*?\n\}",
                SRC / r["file"],
            ],
            text=True,
        ).removesuffix("\n")
    if arm == "checkout":
        return subprocess.check_output(
            [
                "rg",
                "--no-config",
                "-m1",
                "-A48",
                r"\bfn " + r["short_name"] + r"\b",
                SRC / r["file"],
            ],
            text=True,
        )
    return (archive_read if arm == "archive" else container_read)(r["name"])


def run(arm, i, choices):
    request, target, old, new = TASKS[i]
    messages = [{"role": "user", "content": PROMPT + "\nTask: " + request}]
    log = {"task": i, "arm": arm, "turns": [], "passed": False, "input": 0, "output": 0}
    seen = set()
    start = clock()
    for k in range(4):
        reply, usage = ask(messages, None if PILOT else ("read" if k == 0 else "edit"))
        log["input"] += usage["prompt_tokens"]
        log["output"] += usage["completion_tokens"]
        log["turns"].append({"reply": reply, "usage": usage})
        messages.append({"role": "assistant", "content": reply})
        try:
            action = json.loads(reply)
        except ValueError:
            break
        name = action["name"]
        r = choices[name]
        if action["action"] == "edit":
            a, b = action["old"], action["new"]
            s = r["source"]
            log["passed"] = (
                name == target
                and name in seen
                and s.count(a) == 1
                and s.replace(a, b) == s.replace(old, new)
            )
            break
        if k == 3:
            break
        seen.add(name)
        messages.append(
            {
                "role": "user",
                "content": read(arm, r)
                + ("\nNext action?" if PILOT else "\nSubmit the edit now."),
            }
        )
    log["seconds"] = round(clock() - start, 3)
    return log


if __name__ == "__main__":
    choices = catalog(prepare())
    for _, name, old, new in TASKS:
        assert choices[name]["source"].count(old) == 1
    # Each arm occurs twice at each position.
    order = list(itertools.permutations(ARMS))
    random.Random(2027).shuffle(order)
    ask([{"role": "user", "content": PROMPT + "\nTask: inspect the version digits."}])
    filename = "pilot.jsonl" if PILOT else "controlled.jsonl"
    if "--bounded" in sys.argv:
        filename = "bounded.jsonl"
        for r in choices.values():
            assert (
                read("bounded", r)
                == read("archive", r)
                == read("container", r)
                == r["source"]
            )
        order = [["bounded"] for _ in TASKS]
    with (HERE / filename).open("x") as out:
        for i, arms in enumerate(order):
            for arm in arms:
                row = run(arm, i, choices)
                print(
                    i,
                    arm,
                    row["passed"],
                    row["input"],
                    row["output"],
                    row["seconds"],
                    flush=True,
                )
                print(json.dumps(row), file=out, flush=True)
