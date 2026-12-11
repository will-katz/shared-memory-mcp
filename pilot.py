"""Replay a small, labeled handoff pilot; optionally seed only real decisions."""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from handoffs import ROOT, STATE, project
from memory import Store


def load(store, include_fixtures):
    data = json.loads((ROOT / "pilot.json").read_text())
    keys = {}
    for r in data["records"]:
        if not include_fixtures and r["source"].startswith("fixture:"):
            continue
        keys[r["id"]] = store.save(r["text"], r["source"], r["speaker"], r["date"], keys.get(r.get("supersedes")))
    return data["cases"], {v: k for k, v in keys.items()}


def run():
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        cases, names = load(store, True)
        passed = 0
        for case in cases:
            t = time.monotonic()
            rows = store.recall(case["query"])
            ids = [names[r["id"]] for r in rows]
            ok = (ids[:1] == [case["expect"]] if case["expect"] else not ids) and case.get("reject") not in ids
            passed += ok
            print(json.dumps({"query": case["query"], "matches": ids, "pass": ok,
                              "ms": round((time.monotonic() - t) * 1000, 1)}))
        return passed == len(cases)


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed-project", help="Save the five actual planning records only (no synthetic history)")
    args = p.parse_args()
    if args.seed_project:
        _, names = load(Store(project(STATE, args.seed_project)), False)
        print(f"{len(names)} project decisions available.")
    else:
        raise SystemExit(0 if run() else 1)
