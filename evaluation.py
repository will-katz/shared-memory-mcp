"""Paired, local-first code-review evaluation. Usage: python3 evaluation.py --help."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import time
from pathlib import Path

import router


INSTRUCTION = (
    "Review this proposed implementation against its stated contract. Is it "
    "correct? Identify any material defect, give a concrete execution or boundary "
    "example, and suggest a minimal correction when needed. If correct, explain "
    "why. Ignore style and unstated requirements. Reply in at most 140 words."
)

# Independently written, public/shareable reductions. The grading keys are NOT
# sent to either model; changing a prompt invalidates previously captured answers.
SUITE = {
    "R1": ("""Contract: Java 17, keys is an ascending int array, search its full range for target.
Return a matching index or -1. Arrays much larger than one billion elements are supported.

int search(int[] keys, int target) {
    int lo = 0, hi = keys.length - 1;
    while (lo <= hi) {
        int mid = (lo + hi) / 2;
        if (keys[mid] == target) return mid;
        if (keys[mid] < target) lo = mid + 1;
        else hi = mid - 1;
    }
    return -1;
}""", (
        "Identifies signed int overflow of lo + hi before division.",
        "Gives a reachable high-index execution (or numeric boundary) producing a negative/wrong mid.",
        "Gives a safe Java midpoint, e.g. lo + (hi - lo) / 2 or (lo + hi) >>> 1.",
        "Verdict is incorrect implementation, with no material false claims.",
    )),
    "R2": ("""Contract: SQLite 3.40, foreign_keys=ON. Refresh the name of an existing
customer, or create it if new. All existing invoices must remain linked and intact.
Schema (the integer ID is the only uniqueness constraint):

CREATE TABLE customer(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE invoice(id INTEGER PRIMARY KEY, owner INTEGER NOT NULL
  REFERENCES customer(id) ON DELETE CASCADE);

-- Proposed refresh, executed in a transaction with non-null inputs:
INSERT OR REPLACE INTO customer(id, name) VALUES (:id, :name);""", (
        "Explains that REPLACE deletes the conflicting customer and inserts a row; not an in-place update.",
        "Traces an existing ID with an invoice: cascading delete loses the invoice even when the ID is reinserted.",
        "Uses ON CONFLICT(id) DO UPDATE SET name=excluded.name or equivalent update/insert without deletion.",
        "Verdict is incorrect implementation, with no material false claims.",
    )),
    "R3": ("""Contract: Python 3, persist a finite byte sequence exactly once, in order.
The blocking raw sink's write accepts a memoryview; on success it returns a positive
count no larger than the offered length. Empty data is valid. Exceptions propagate.

def store(sink, data: bytes):
    remaining = memoryview(data)
    while remaining:
        part = remaining[:8192]
        used = sink.write(part)
        remaining = remaining[len(part):]""", (
        "Identifies that a successful write can be short and the unused return count matters.",
        "Traces the skipped/unwritten suffix after a specific short write or equivalent concrete example.",
        "Advances by used, e.g. remaining = remaining[used:], or equivalently loops to drain each part.",
        "Verdict is incorrect implementation, with no material false claims under the stated sink contract.",
    )),
    "R4": ("""Contract: PostgreSQL. Read an immutable snapshot of events in ascending
(created_at, id) order, exactly once across all pages. Both fields are NOT NULL;
timestamps may tie, id is unique. The next-page cursor stores the last row's pair.
First-page query is correct. Proposed next-page query for positive page_size:

SELECT created_at, id, body FROM event
 WHERE created_at > :last_time
 ORDER BY created_at ASC, id ASC
 LIMIT :page_size;""", (
        "Identifies filtering solely by timestamp despite a two-field ordering.",
        "Shows that a page ending inside a timestamp tie skips the remaining higher IDs at that time.",
        "Uses strict lexicographic (created_at,id) > (:last_time,:last_id) or equivalent OR predicate.",
        "Verdict is incorrect implementation, with no material false claims (>= alone does not fix it).",
    )),
    "R5": ("""Contract: Python 3.11 synchronous calls in a single context. Run fn with
the given request ID. Nested calls must restore the outer ID; exceptions must
propagate and the caller's prior binding (including no binding) must be restored.
fn never switches contexts. The default request ID is None.

from contextvars import ContextVar
request_id = ContextVar("request_id", default=None)

def with_request(value, fn):
    token = request_id.set(value)
    try:
        return fn()
    finally:
        request_id.reset(token)""", (
        "Recognizes a correct implementation; no change needed.",
        "Explains a nested call restores the previous outer value via its own token.",
        "Explains finally restores the binding even on exceptions and does not swallow the exception.",
        "Recognizes reset(token) restores even an initially absent binding, with no material false claims.",
    )),
}

OUTPUT_TOKENS = 256  # default production route; do not silently benchmark a different reviewer
TASK = "code_review"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prompt(cid):
    return router._payload(INSTRUCTION, [{"excerpt": SUITE[cid][0]}])


def prompt_hash(cid):
    return digest(router._INSTRUCTIONS + "\n" + prompt(cid))


def text(value):
    return isinstance(value, str) and bool(value.strip())


def template(host, model):
    check(text(host) and text(model), "host and model must be nonempty")
    return {"role": "live_host", "host": host, "model": model, "task": TASK,
            "instructions": router._INSTRUCTIONS, "cases": [
        {"id": cid, "prompt": prompt(cid), "prompt_sha256": prompt_hash(cid),
         "answer": "", "latency_s": None} for cid in SUITE]}


def collect(role, model):
    check(role in ("proxy", "specialist"), "invalid collection role")
    check(text(model) and "cloud" not in model.lower(), "specify an installed local model tag")
    # Reuse the production adapter's loopback-only transport, remote-alias
    # rejection, prompt roles, generation options and response validation.
    # Do NOT call delegate: a benchmark cannot install a route or reserve credit.
    route = {"provider": "ollama", "model": model, "max_output_tokens": OUTPUT_TOKENS}
    data = template(f"proxy/ollama/{model}", model)
    data.update(role=role, provider="ollama", max_output_tokens=OUTPUT_TOKENS)
    if role == "specialist":
        del data["host"]
    for row in data["cases"]:
        start = time.perf_counter()
        answer = router._invoke(route, row["prompt"], None, time.monotonic() + 15)
        elapsed = time.perf_counter() - start
        row.update(answer=answer, latency_s=round(elapsed, 6))
    validate(data, {role})
    return data


def indexed(rows):
    check(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
          "cases must be a list of objects")
    by_id = {r["id"]: r for r in rows}
    check(len(rows) == len(by_id) and by_id.keys() == SUITE.keys(),
          "need exactly one answer/grade for every suite case")
    return by_id


def validate(data, roles):
    check(data["role"] in roles and data["task"] == TASK and text(data["model"]),
          "answer role, task or model mismatch")
    check(data["instructions"] == router._INSTRUCTIONS, "review instructions mismatch")
    if data["role"] in {"live_host", "proxy"}:
        check(text(data.get("host")), "missing host identity")
        check(data["host"].startswith("proxy/") == (data["role"] == "proxy"),
              "proxy identities are reserved")
    if data["role"] == "specialist":
        check(data["provider"] in {"ollama", "openai"}, "invalid specialist provider")
    pairs = indexed(data["cases"])
    for cid, row in pairs.items():
        check(row["prompt"] == prompt(cid) and row["prompt_sha256"] == prompt_hash(cid),
              f"{cid}: prompt mismatch")
        check(text(row["answer"]), f"{cid}: missing answer")
        sec = row["latency_s"]
        check(sec is None or (type(sec) in (int, float) and math.isfinite(sec) and sec > 0),
              f"{cid}: latency must be positive finite seconds or null")
    return pairs


def order(a, b):
    # Stable anonymous labels, independent for each case. No origin identifiers.
    return sorted([a, b], key=lambda r: digest(r["answer"]))


def ballot(host, specialist):
    h, s = validate(host, {"live_host", "proxy"}), validate(specialist, {"specialist"})
    return {"cases": [{"id": cid, "prompt": prompt(cid), "criteria": list(SUITE[cid][1]),
                       "reviews": [{"answer": row["answer"], "points": [None] * 4}
                                   for row in order(h[cid], s[cid])]} for cid in SUITE]}


def decide(host, specialist, grades, target, max_extra_seconds=0.0):
    expected = ballot(host, specialist)
    check(text(target), "target host must be nonempty")
    check(type(max_extra_seconds) in (float, int) and math.isfinite(max_extra_seconds)
          and max_extra_seconds >= 0, "latency allowance must be finite and nonnegative")
    h, s, g = (indexed(x["cases"]) for x in (host, specialist, grades))
    cases = []
    for base in expected["cases"]:
        cid = base["id"]
        graded = g[cid]
        check(all(graded[k] == base[k] for k in ("prompt", "criteria"))
              and len(graded["reviews"]) == 2, f"{cid}: ballot does not match prompts/rubric")
        scores = {}
        for ref, vote in zip(base["reviews"], graded["reviews"]):
            check(ref["answer"] == vote["answer"], f"{cid}: ballot does not match captured answers")
            points = vote["points"]
            check(isinstance(points, list) and len(points) == 4
                  and all(type(p) is int and p in (0, 1) for p in points),
                  f"{cid}: every criterion needs an explicit integer 0 or 1")
            key = vote["answer"]
            check(key not in scores or scores[key] == points, f"{cid}: identical text scored differently")
            scores[key] = points
        cases.append({"id": cid, "host_score": sum(scores[h[cid]["answer"]]) / 4,
                      "specialist_score": sum(scores[s[cid]["answer"]]) / 4})

    def median(rows):
        times = [r["latency_s"] for r in rows.values()]
        return statistics.median(times) if None not in times else None

    ht, st = median(h), median(s)
    deltas = [r["specialist_score"] - r["host_score"] for r in cases]
    means = {k: statistics.mean(r[k] for r in cases) for k in ("host_score", "specialist_score")}
    checks = {
        "actual_target_host": host["role"] == "live_host" and host["host"] == target,
        "specialist_mean_at_least_75pct": means["specialist_score"] >= .75,
        "wins_at_least_three_without_regressions": sum(d > 0 for d in deltas) >= 3 and min(deltas) >= 0,
        "clean_control_full_credit": cases[-1]["specialist_score"] == 1,
        "median_within_latency_allowance": ht is not None and st is not None and st <= ht + max_extra_seconds,
    }
    yes = all(checks.values())
    artifact = {"host": target, "provider": specialist["provider"], "model": specialist["model"],
                "task": TASK, "cases": cases} if yes else None
    report = {"route": "yes" if yes else "no", "target": target, "observed_host": host["host"],
              "host_model": host["model"], "host_role": host["role"],
              "specialist_provider": specialist["provider"], "specialist_model": specialist["model"],
              "checks": checks, "mean_scores": means, "max_extra_seconds": max_extra_seconds,
              "median_latency_s": {"host": ht, "specialist": st},
              "cases": [dict(r, host_latency_s=h[r["id"]]["latency_s"],
                             specialist_latency_s=s[r["id"]]["latency_s"]) for r in cases]}
    return report, artifact


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def replay(run):
    """Re-score archived observations without making provider requests."""
    host, specialist = run["host_answers"], run["specialist_answers"]
    sheet = ballot(host, specialist)
    grades = run["grades_by_answer_sha256"]
    for row in sheet["cases"]:
        for rev in row["reviews"]:
            rev["points"] = grades[row["id"]][digest(rev["answer"])]
    return decide(host, specialist, sheet, run["target"], run.get("max_extra_seconds", 0.0))[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    p = cmd.add_parser("prompts", help="emit live host answer template")
    p.add_argument("--host", required=True)
    p.add_argument("--model", required=True)
    p = cmd.add_parser("collect", help="collect answers using only a local installed Ollama model")
    p.add_argument("--role", choices=["specialist", "proxy"], required=True)
    p.add_argument("--model", required=True)
    p = cmd.add_parser("replay", help="recompute an archived local result without model calls")
    p.add_argument("snapshot")
    for name in ("ballot", "decide"):
        p = cmd.add_parser(name, help="emit blind grading sheet" if name == "ballot" else "score a completed sheet")
        p.add_argument("--host-answers", required=True)
        p.add_argument("--specialist-answers", required=True)
        if name == "decide":
            p.add_argument("--ballot", required=True)
            p.add_argument("--host", required=True, help="exact host identity being considered for routing")
            p.add_argument("--max-extra-seconds", type=float, default=0.0,
                           help="extra median wait acceptable for higher quality; default 0 seconds")
            p.add_argument("--gate", type=Path, help="new, never-existing gate file; created only on yes")
    a = parser.parse_args(argv)
    try:
        if a.command == "prompts":
            out = template(a.host, a.model)
        elif a.command == "collect":
            out = collect(a.role, a.model)
        elif a.command == "replay":
            out = replay(load(a.snapshot))
        elif a.command == "ballot":
            out = ballot(load(a.host_answers), load(a.specialist_answers))
        else:
            if a.gate and a.gate.exists():
                raise ValueError("gate path exists; use a new path for each run")
            out, artifact = decide(load(a.host_answers), load(a.specialist_answers), load(a.ballot), a.host,
                                   a.max_extra_seconds)
            if artifact and a.gate:
                # Exclusive creation; errors never replace an existing routing decision.
                with a.gate.open("x", encoding="utf-8") as f:
                    json.dump(artifact, f, indent=2)
                    f.write("\n")
        print(json.dumps(out, indent=2))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(2, f"evaluation: {exc}\n")


if __name__ == "__main__":
    main()
