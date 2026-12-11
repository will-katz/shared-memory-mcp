import contextlib
import copy
import ctypes
import io
import json
import sqlite3
import tempfile
import unittest
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch

import evaluation as ev


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        # Fabricated data is only used to exercise the gate, never as benchmark evidence.
        self.h = ev.template("cursor", "test-host")
        self.s = ev.template("unused", "test-specialist")
        self.s.update(role="specialist", provider="ollama")
        self.s.pop("host")
        for side, prefix, sec in [(self.h, "H", 2), (self.s, "S", 1)]:
            for r in side["cases"]:
                r.update(answer=prefix + r["id"], latency_s=sec)
        self.g = ev.ballot(self.h, self.s)
        for row in self.g["cases"]:
            for rev in row["reviews"]:
                rev["points"] = [int(rev["answer"].startswith("S"))] * 4

    def decision(self, host="cursor"):
        return ev.decide(self.h, self.s, self.g, host)

    def test_exact_gate_contract_when_complete(self):
        self.s["provider"] = "openai"  # imported capture; no API call is made
        out, gate = self.decision()
        self.assertEqual(out["route"], "yes")
        self.assertEqual(gate, {"host": "cursor", "provider": "openai", "model": "test-specialist",
                                "task": "code_review", "cases": [
                                    {"id": c, "host_score": 0, "specialist_score": 1} for c in ev.SUITE]})
        self.assertNotIn("answer", json.dumps(out))

    def test_proxy_or_different_host_never_authorizes(self):
        self.assertIsNone(self.decision("another-host")[1])
        self.h.update(role="proxy", host="proxy/ollama/general")
        self.assertIsNone(self.decision(self.h["host"])[1])
        self.h.update(role="live_host")
        with self.assertRaises(ValueError):
            self.decision()

    def test_no_evidence_for_partial_duplicate_changed_or_invented_prompt(self):
        cases = self.h["cases"]
        for invalid in [cases[:-1], [cases[0]] + cases[:-1], cases + [cases[0]]]:
            with self.subTest(invalid=len(invalid)), self.assertRaises(ValueError):
                ev.ballot(dict(self.h, cases=invalid), self.s)
        for field in ("prompt", "prompt_sha256", "answer"):
            bad = copy.deepcopy(self.h)
            bad["cases"][0][field] = " "
            with self.subTest(field=field), self.assertRaises(ValueError):
                ev.ballot(bad, self.s)

    def test_unmeasured_slower_or_invalid_timing(self):
        for value in (None, float("inf"), float("nan"), -2, True, "1"):
            self.s["cases"][0]["latency_s"] = value
            if value is None:
                self.assertIsNone(self.decision()[1])
            else:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    self.decision()
        for row in self.s["cases"]:
            row["latency_s"] = 3
        self.assertIsNone(self.decision()[1])
        self.assertIsNotNone(ev.decide(self.h, self.s, self.g, "cursor", max_extra_seconds=1)[1])

    def test_sheet_is_blind_bound_to_cases_and_requires_explicit_grades(self):
        sheet = ev.ballot(self.h, self.s)
        self.assertNotIn("test-specialist", json.dumps(sheet))
        self.assertNotIn("latency", json.dumps(sheet))
        with self.assertRaises(ValueError):
            ev.decide(self.h, self.s, sheet, "cursor")
        row = self.g["cases"][0]
        for field, value in (("criteria", ["different"] * 4), ("prompt", "different")):
            with self.subTest(field=field), patch.dict(row, {field: value}), self.assertRaises(ValueError):
                self.decision()
        for bad in ([True] * 4, [2] * 4, [1] * 3, "0000"):
            with self.subTest(bad=bad), patch.dict(row["reviews"][0], points=bad), self.assertRaises(ValueError):
                self.decision()
        self.h["cases"][0]["answer"] += " changed"
        with self.assertRaises(ValueError):
            self.decision()

    def test_identical_answer_must_earn_identical_grade(self):
        self.s["cases"][0]["answer"] = self.h["cases"][0]["answer"]
        self.g["cases"][0] = ev.ballot(self.h, self.s)["cases"][0]
        a, b = self.g["cases"][0]["reviews"]
        a["points"], b["points"] = [0] * 4, [1] * 4
        with self.assertRaises(ValueError):
            self.decision()

    def test_gate_requires_control_and_multiple_wins_without_regressions(self):
        for i in range(5):
            row = self.g["cases"][i]
            s, h = sorted(row["reviews"], key=lambda r: r["answer"], reverse=True)
            s["points"] = h["points"] = [1] * 4
            if i >= 2:
                self.assertIsNone(self.decision()[1])
        self.setUp()
        for i in [0, 4]:
            row = self.g["cases"][i]
            s, h = sorted(row["reviews"], key=lambda r: r["answer"], reverse=True)
            s["points"], h["points"] = [1, 1, 1, 0], [1] * 4 if i == 0 else [0] * 4
            self.assertIsNone(self.decision()[1])
            s["points"], h["points"] = [1] * 4, [0] * 4

    def test_cli_writes_new_positive_gate_only(self):
        with tempfile.TemporaryDirectory() as d:
            args = []
            for name, data in [("host-answers", self.h), ("specialist-answers", self.s), ("ballot", self.g)]:
                path = Path(d, name)
                path.write_text(json.dumps(data))
                args.extend(["--" + name, str(path)])
            gate = Path(d, "gate.json")
            args.extend(["--gate", str(gate)])
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                ev.main(["decide", "--host", "another-host", *args])
                self.assertFalse(gate.exists())
                ev.main(["decide", "--host", "cursor", *args])
                self.assertEqual(json.loads(gate.read_text()), self.decision()[1])
                route = {"evidence": gate.name, "provider": "ollama", "model": "test-specialist"}
                self.assertTrue(ev.router._qualified(gate.parent, "cursor", route))
                self.assertFalse(ev.router._qualified(gate.parent, "another-host", route))
                with self.assertRaises(SystemExit):
                    ev.main(["decide", "--host", "cursor", *args])

    def test_local_collection_never_sends_rubric(self):
        calls = []

        def fake(provider, path, data, timeout):
            self.assertEqual(provider, "ollama")
            if path == "/api/show":
                return {"model_info": {"general.architecture": "local"}, "details": {"format": "gguf"}}
            self.assertEqual(path, "/api/chat")
            calls.append(data)
            return {"model": "local:1", "done": True, "message": {"content": "answer"}}

        with patch.object(ev.router, "_post", side_effect=fake), patch.object(
            ev.time, "perf_counter", side_effect=list(range(10))
        ):
            result = ev.collect("specialist", "local:1")
        self.assertEqual(result["role"], "specialist")
        self.assertEqual([x["messages"] for x in calls], [
            [{"role": "system", "content": ev.router._INSTRUCTIONS},
             {"role": "user", "content": ev.prompt(c)}] for c in ev.SUITE])
        self.assertTrue(all(x["latency_s"] == 1 for x in result["cases"]))

    def test_refuses_remote_model_before_inference(self):
        with patch.object(ev.router, "_post", return_value={"remote_model": "cloud-model"}) as api:
            with self.assertRaises(ValueError):
                ev.collect("specialist", "alias:1")
            self.assertEqual(api.call_count, 1)


class GroundTruthTests(unittest.TestCase):
    """Reproduce the boundary conditions without a model, network or credentials."""
    def test_r1_signed_midpoint(self):
        lo, hi = 1_100_000_000, 1_500_000_000
        self.assertLess(ctypes.c_int32(lo + hi).value // 2, 0)
        self.assertEqual(lo + (hi - lo) // 2, 1_300_000_000)

    def test_r2_replace_loses_children_but_upsert_preserves(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE customer(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE invoice(id INTEGER PRIMARY KEY, owner REFERENCES customer(id) ON DELETE CASCADE);
            INSERT INTO customer VALUES (1,'old');
            INSERT INTO invoice VALUES (7,1);
        """)
        db.execute("INSERT INTO customer VALUES (1,'new') ON CONFLICT(id) DO UPDATE SET name=excluded.name")
        self.assertEqual(db.execute("SELECT id FROM invoice").fetchall(), [(7,)])
        db.execute("INSERT OR REPLACE INTO customer VALUES (1,'again')")
        self.assertEqual(db.execute("SELECT id FROM invoice").fetchall(), [])

    def test_r3_short_write(self):
        def store(advance_by_written):
            output, remaining = bytearray(), memoryview(b"abcdef")
            while remaining:
                part = remaining[:8192]
                used = min(2, len(part))
                output.extend(part[:used])
                remaining = remaining[used if advance_by_written else len(part):]
            return bytes(output)
        self.assertEqual(store(False), b"ab")
        self.assertEqual(store(True), b"abcdef")

    def test_r4_keyset_tie(self):
        rows = [(2, 10), (2, 11), (3, 5)]
        cursor = rows[0]
        self.assertEqual([r for r in rows if r[0] > cursor[0]], [(3, 5)])
        self.assertEqual([r for r in rows if r > cursor], rows[1:])

    def test_r5_nested_restore_after_exception(self):
        var = ContextVar("request_id", default=None)

        def call(value, fn):
            token = var.set(value)
            try:
                return fn()
            finally:
                var.reset(token)

        def outer():
            with self.assertRaises(ZeroDivisionError):
                call("inner", lambda: 1 / 0)
            self.assertEqual(var.get(), "outer")
        call("outer", outer)
        self.assertIsNone(var.get())
        self.assertEqual(var.get("absent"), "absent")


if __name__ == "__main__":
    unittest.main()
