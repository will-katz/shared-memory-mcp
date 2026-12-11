"""Offline tests. No real API key, daemon, HTTP server or external requests."""

import hashlib
import http.client
import json
import multiprocessing
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import router


NOW = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
HOST = "desktop/host-model"
MODEL = "gpt-4o-mini-2024-07-18"
OTHER_MODEL = "gpt-4.1-mini-2025-04-14"
EXCERPTS = [{"excerpt": "assert queue.pop() == first", "source": "do-not-send", "url": "do-not-send"}]
INFO = {"model_info": {"general.architecture": "llama"}, "details": {"format": "gguf"}}
# Independent calculation: 128,000 input @ $0.15/M; 256 output @ $0.60/M.
BOUND = 19_354


def _process_call(state, ident):
    with (patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}, clear=True),
          patch.object(router, "_now", return_value=NOW), patch.object(router, "_invoke", return_value="ok")):
        return router.delegate(Path(state), "code_review", "review", EXCERPTS, ident)


class Routing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.start(patch.dict("os.environ", {"OPENAI_API_KEY": "test-key"}, clear=True))
        self.clock = self.start(patch.object(router, "_now", return_value=NOW))
        self.post = self.start(patch.object(router, "_post", side_effect=self.respond))
        self.number = 0

    def start(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def respond(self, provider, path, body, timeout, key=None):
        if path == "/api/show":
            return INFO
        message = {"role": "assistant", "content": "Check the empty queue case (E1)."}
        if provider == "ollama":
            return {"model": body["model"], "done": True, "message": message}
        return {"model": body["model"], "choices": [{"message": message}]}

    def save(self, name, data):
        (self.state / name).write_text(json.dumps(data), encoding="utf-8")

    def gate(self, provider, model):
        return {"host": HOST, "model": model, "provider": provider, "task": "code_review", "cases": [
            {"id": str(i), "host_score": .25, "specialist_score": .75} for i in range(5)
        ]}

    def route(self, tier="local", model=None):
        provider = "ollama" if tier == "local" else "openai"
        model = model or ("reviewer:1b" if tier == "local" else MODEL)
        self.number += 1
        name = f"gate-{self.number}.json"
        self.save(name, self.gate(provider, model))
        route = {"provider": provider, "model": model, "evidence": name}
        if tier != "local":
            other = model == OTHER_MODEL
            route.update(tier=tier, input_microusd_per_million=400_000 if other else 150_000,
                         output_microusd_per_million=1_600_000 if other else 600_000,
                         prices_verified_at=NOW.isoformat())
        return route

    def config(self, *routes, **settings):
        self.save("routing.json", {"host": HOST, "routes": list(routes), **settings})

    def credit(self, **kw):
        return {"no_overage": True, "verified_at": NOW.isoformat(),
                "api_key_sha256": hashlib.sha256(b"test-key").hexdigest(),
                "expires_at": (NOW + timedelta(days=2)).isoformat(), "remaining_microusd": BOUND, **kw}

    def call(self, ident=None, **kw):
        if ident is None:
            self.number += 1
            ident = f"req-{self.number}"
        return router.delegate(self.state, kw.get("task", "code_review"), kw.get("constraints", "review"),
                               kw.get("excerpts", EXCERPTS), ident)

    def reservations(self):
        with closing(sqlite3.connect(self.state / "routing.sqlite3")) as db:
            return db.execute("SELECT request_id,month,tier,microusd FROM reservations ORDER BY request_id").fetchall()

    def test_bad_inputs_and_other_tasks_do_not_create_ledger(self):
        for bad in ["", "space here", "a" * 129, "x\n", None]:
            self.assertEqual(router.delegate(self.state, "code_review", "", EXCERPTS, bad)["reason"], "invalid_request_id")
        for kwargs in [{"task": "recall"}, {"excerpts": []}, {"constraints": "é" * 2049},
                       {"excerpts": [1]}, {"excerpts": [{"text": " "}]}, {"excerpts": EXCERPTS * 9},
                       {"constraints": "\ud800"}, {"excerpts": [{"text": "x" * 4096}] * 4}]:
            self.assertEqual(self.call(**kwargs)["status"], "host_only")
        self.post.assert_not_called()
        self.assertFalse((self.state / "routing.sqlite3").exists())

    def test_absent_invalid_and_unsupported_config(self):
        self.assertEqual(self.call()["reason"], "routing_unconfigured_or_invalid")
        for raw in [b"{}", b"null", b"\xff", b"[" * 1500, b'{"routes":[],"host":"X","host":"Y"}']:
            (self.state / "routing.json").write_bytes(raw)
            self.assertEqual(self.call()["status"], "host_only")
        route = self.route()
        for overrides in [{"provider": "chatgpt_plus"}, {"tier": "subscription"}, {"max_output_tokens": True},
                          {"timeout_seconds": 0}, {"url": "https://example.test"}, {"model": ""}]:
            self.config({**route, **overrides})
            self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()

    def test_gate_requires_exact_identity_task_and_paired_winning_cases(self):
        route = self.route()
        good = self.gate("ollama", route["model"])
        cases = good["cases"]
        variants = [
            {"host": "different"}, {"provider": "openai"}, {"model": "other"}, {"task": "rewrite"},
            {"cases": cases[:2]}, {"cases": [cases[0]] * 3}, {"cases": [{"id": "missing"}] * 4},
        ]
        for value in [False, float("nan"), float("inf"), -.5, None, "1"]:
            variants.append({"cases": [{**cases[0], "specialist_score": value}, *cases[1:]]})
        for value in [.25, .1]:
            variants.append({"cases": [{**r, "specialist_score": value} for r in cases]})
        self.config(route)
        for change in variants:
            with self.subTest(change=change):
                self.save(route["evidence"], {**good, **change})
                self.assertEqual(self.call()["reason"], "no_eligible_available_route")
        self.config(route, host="proxy/test")
        self.save(route["evidence"], {**good, "host": "proxy/test"})
        self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()

    def test_connector_bound_host_cannot_route_or_replay_another_hosts_review(self):
        self.config(self.route("paid"), paid_monthly_cap_microusd=BOUND)

        def call_as(host, ident):
            return router.delegate(self.state, "code_review", "review", EXCERPTS, ident, expected_host=host)

        self.assertEqual(call_as("other/host", "wrong")["reason"], "host_not_evaluated")
        self.post.assert_not_called()
        completed = call_as(HOST, "right")
        self.assertEqual(completed["status"], "delegated")
        self.assertEqual(call_as("other/host", "right")["reason"], "request_id_conflict")
        self.assertEqual(call_as(HOST, "right"), completed)
        self.post.assert_called_once()

    def test_missing_traversal_and_symlinked_evidence(self):
        route = self.route()
        (self.state / "pointer.json").symlink_to(self.state / route["evidence"])
        for bad in ["../" + route["evidence"], str(self.state / route["evidence"]), "missing.json", "pointer.json"]:
            self.config({**route, "evidence": bad})
            self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()

    def test_local_wins_and_only_explicit_text_is_forwarded(self):
        self.config(self.route("paid"), self.route("credit"), self.route(), paid_monthly_cap_microusd=BOUND,
                    credit_monthly_cap_microusd=BOUND, credit=self.credit())
        res = self.call("stable-id", excerpts=EXCERPTS + [{"text": "second", "rate": 1, "key": "do-not-send"}])
        self.assertEqual((res["tier"], res["reserved_microusd"]), ("local", 0))
        self.assertIn("E1", res["result"])
        self.assertEqual([c.args[1] for c in self.post.call_args_list], ["/api/show", "/api/chat"])
        _, _, body, _ = self.post.call_args.args
        text = json.dumps(body)
        for private in ["do-not-send", "test-key", HOST, "stable-id", str(self.state)]:
            self.assertNotIn(private, text)
        self.assertNotIn("tools", body)
        payload = json.loads(body["messages"][1]["content"])
        self.assertEqual(payload, {"task": "code_review", "constraints": "review", "excerpts": [
            {"label": "E1", "text": EXCERPTS[0]["excerpt"]}, {"label": "E2", "text": "second"}]})
        self.assertEqual(self.reservations(), [])

    def test_cloud_named_or_remote_alias_not_used_as_local(self):
        self.config(self.route(model="model:cloud"))
        self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()
        self.config(self.route())
        for info in [{}, {**INFO, "remote_model": "cloud-backed-alias"}, {**INFO, "remote_host": "https://remote"},
                     {**INFO, "details": {"format": "not-gguf"}}]:
            self.post.side_effect = None
            self.post.return_value = info
            self.assertEqual(self.call()["status"], "host_only")
        self.assertTrue(all(c.args[1] == "/api/show" for c in self.post.call_args_list))

    def test_local_failure_then_credit_then_separately_capped_paid(self):
        paid, credit, local = self.route("paid"), self.route("credit"), self.route()
        self.config(paid, local, credit, paid_monthly_cap_microusd=BOUND, credit_monthly_cap_microusd=BOUND,
                    credit=self.credit(remaining_microusd=BOUND * 10))

        def fake(provider, *args):
            if provider == "ollama":
                raise TimeoutError
            return self.respond(provider, *args)

        self.post.side_effect = fake
        self.assertEqual(self.call("credit")["tier"], "credit")
        self.assertEqual(self.call("paid")["tier"], "paid")
        self.assertEqual(self.call("empty")["status"], "host_only")
        self.assertEqual(self.reservations(), [("credit", "2026-12", "credit", BOUND), ("paid", "2026-12", "paid", BOUND)])

    def test_zero_defaults_and_missing_credentials(self):
        credit, paid = self.route("credit"), self.route("paid")
        self.config(credit, paid, credit=self.credit())
        self.assertEqual(self.call()["status"], "host_only")
        self.config(credit, paid, credit=self.credit(), paid_monthly_cap_microusd=BOUND, credit_monthly_cap_microusd=BOUND)
        for value in ["", "malformed\nkey"]:
            with patch.dict("os.environ", {"OPENAI_API_KEY": value}, clear=True):
                self.assertEqual(self.call()["status"], "host_only")
        self.assertEqual(self.reservations(), [])
        self.post.assert_not_called()

    def test_expired_unverified_unsafe_credit_declined(self):
        credit = self.route("credit")
        for changes in [{"verified_at": (NOW - timedelta(days=1)).isoformat()}, {"verified_at": "yesterday"},
                        {"verified_at": (NOW + timedelta(seconds=1)).isoformat()}, {"remaining_microusd": BOUND - 1},
                        {"remaining_microusd": True}, {"no_overage": False}, {"expires_at": NOW.isoformat()},
                        {"api_key_sha256": "bound-to-a-different-account-key"}]:
            self.config(credit, credit_monthly_cap_microusd=BOUND, credit=self.credit(**changes))
            self.assertEqual(self.call()["status"], "host_only")
        self.assertEqual(self.reservations(), [])
        self.post.assert_not_called()

    def test_unverified_rates_and_unknown_model_fail_closed(self):
        paid = self.route("paid")
        for change in [{"prices_verified_at": (NOW - timedelta(days=1)).isoformat()},
                       {"prices_verified_at": "2026-12-10"}, {"prices_verified_at": None},
                       {"input_microusd_per_million": 149999}, {"output_microusd_per_million": True},
                       {"input_microusd_per_million": 150000.5}, {"max_output_tokens": 0},
                       {"max_output_tokens": 2049}, {"tier": "included"}, {"model": "gpt-4o-mini"}]:
            self.config({**paid, **change}, paid_monthly_cap_microusd=10**14)
            self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()

    def test_full_context_plus_output_rounded_up_committed_before_dispatch(self):
        paid = self.route("paid")
        self.config(paid, paid_monthly_cap_microusd=BOUND - 1)
        self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_not_called()
        self.config(paid, paid_monthly_cap_microusd=BOUND)

        def inspect(*args):
            self.assertEqual(self.reservations(), [("one", "2026-12", "paid", BOUND)])
            self.assertEqual(args[2]["max_completion_tokens"], 256)
            self.assertEqual(args[2]["n"], 1)
            self.assertIs(args[2]["store"], False)
            self.assertEqual(args[2]["service_tier"], "default")
            return self.respond(*args)

        self.post.side_effect = inspect
        self.assertEqual(self.call("one")["reserved_microusd"], BOUND)
        self.assertEqual(self.call()["status"], "host_only")
        self.post.assert_called_once()

    def test_monthly_cap_shared_across_models_and_config_edits(self):
        a = self.route("paid")
        b = self.route("paid", OTHER_MODEL)
        other_bound = 419_440  # (1047576*400000 + 256*1600000)/1000000, exactly
        cap = other_bound + BOUND - 1
        self.config(a, paid_monthly_cap_microusd=cap)
        success = self.call("stable")
        self.config(b, paid_monthly_cap_microusd=cap)
        self.assertEqual(self.call("stable"), success)
        self.assertEqual(self.call("second")["status"], "host_only")
        self.assertEqual(self.call("stable", constraints="new prompt")["reason"], "request_id_conflict")
        self.config(b, paid_monthly_cap_microusd=cap + 1)
        self.assertEqual(self.call("third")["reserved_microusd"], other_bound)
        self.assertEqual(self.post.call_count, 2)

    def test_month_roll_requires_new_credit_verification_but_never_resets_request_id(self):
        before = datetime(2026, 12, 31, 23, 55, tzinfo=timezone.utc)
        after = before + timedelta(minutes=10)
        credit = {**self.route("credit"), "prices_verified_at": before.isoformat()}
        wallet = self.credit(verified_at=before.isoformat(), expires_at=(after + timedelta(days=2)).isoformat())
        self.config(credit, credit_monthly_cap_microusd=BOUND, credit=wallet)
        self.clock.return_value = before
        done = self.call("stable")
        self.clock.return_value = after
        self.assertEqual(self.call("stable"), done)
        self.assertEqual(self.call()["status"], "host_only")
        self.config(credit, credit_monthly_cap_microusd=BOUND, credit={**wallet, "verified_at": after.isoformat()})
        self.assertEqual(self.call("new-month")["status"], "delegated")
        self.assertEqual({r[1] for r in self.reservations()}, {"2026-12", "2027-01"})

    def test_credit_snapshots_do_not_reset_prior_reservations(self):
        credit = self.route("credit")
        self.config(credit, credit_monthly_cap_microusd=BOUND * 3, credit=self.credit())
        self.assertEqual(self.call()["status"], "delegated")
        self.clock.return_value += timedelta(minutes=10)
        self.config(credit, credit_monthly_cap_microusd=BOUND * 3,
                    credit=self.credit(verified_at=self.clock.return_value.isoformat(), remaining_microusd=BOUND * 2 - 1))
        self.assertEqual(self.call()["status"], "host_only")
        self.assertEqual(len(self.reservations()), 1)

    def test_latency_does_not_dispatch_on_expired_or_edited_approval(self):
        local, paid = self.route(), self.route("paid")
        for action in [lambda: setattr(self.clock, "return_value", NOW + timedelta(days=1)),
                       lambda: self.config(local, paid, paid_monthly_cap_microusd=0),
                       lambda: self.save(paid["evidence"], {})]:
            self.clock.return_value = NOW
            self.config(local, paid, paid_monthly_cap_microusd=BOUND)

            def unavailable(provider, *_):
                self.assertEqual(provider, "ollama")
                action()
                raise OSError

            self.post.side_effect = unavailable
            self.assertEqual(self.call()["status"], "host_only")
        self.assertEqual(self.reservations(), [])

    def test_slow_local_metadata_exhausts_global_deadline_without_external_charge(self):
        self.config(self.route(), self.route("paid"), paid_monthly_cap_microusd=BOUND)
        with patch.object(router.time, "monotonic", return_value=100) as tick:
            def slow(*args):
                tick.return_value = 131
                return self.respond(*args)

            self.post.side_effect = slow
            self.assertEqual(self.call()["status"], "host_only")
        self.assertEqual(self.reservations(), [])
        self.post.assert_called_once()

    def test_api_failure_retains_full_bound_no_retry_and_no_paid_fallback(self):
        credit, paid = self.route("credit"), self.route("paid")
        self.config(credit, paid, paid_monthly_cap_microusd=BOUND*10, credit_monthly_cap_microusd=BOUND*10,
                    credit=self.credit(remaining_microusd=BOUND*10))
        for n, value in enumerate([TimeoutError("secret"), ConnectionResetError("secret"),
                                   http.client.IncompleteRead(b"secret"), {"choices": []},
                                   {"model": MODEL, "choices": []},
                                   {"model": MODEL, "choices": [{"message": {"tool_calls": ["x"]}}]}]):
            self.post.side_effect = value if isinstance(value, Exception) else None
            self.post.return_value = value
            first = self.call(str(n))
            self.assertEqual(first["reason"], "api_result_unavailable")
            self.assertEqual(first["reserved_microusd"], BOUND)
            self.assertEqual(first, self.call(str(n)))
            self.assertNotIn("secret", str(first))
        self.assertEqual(self.post.call_count, 6)
        self.assertTrue(all(r[2:] == ("credit", BOUND) for r in self.reservations()))

    def test_crash_after_reservation_persists_claim_and_full_charge(self):
        self.config(self.route("paid"), paid_monthly_cap_microusd=BOUND)
        self.post.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.call("crash")
        self.assertEqual(self.call("crash")["reason"], "in_progress_or_interrupted")
        self.assertEqual(self.call("other")["status"], "host_only")
        self.assertEqual(self.reservations(), [("crash", "2026-12", "paid", BOUND)])
        self.post.assert_called_once()

    def test_concurrent_duplicate_returns_without_waiting_for_provider(self):
        self.config(self.route("paid"), paid_monthly_cap_microusd=BOUND*4)
        entered, finish = threading.Event(), threading.Event()

        def slow(*args):
            entered.set()
            self.assertTrue(finish.wait(5))
            return self.respond(*args)

        self.post.side_effect = slow
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(self.call, "same")
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.call("same")["reason"], "in_progress_or_interrupted")
            finally:
                finish.set()
            done = running.result(5)
        self.assertEqual(self.call("same"), done)
        self.post.assert_called_once()

    def test_distinct_processes_share_single_project_cap(self):
        self.config(self.route("paid"), paid_monthly_cap_microusd=BOUND*3 - 1)
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(4) as pool:
            results = pool.starmap(_process_call, [(str(self.state), str(i)) for i in range(12)])
        self.assertEqual(sum(r["status"] == "delegated" for r in results), 2)
        self.assertEqual(sum(r[3] for r in self.reservations()), BOUND * 2)

    def test_corrupt_or_missing_state_disables_all_dispatch(self):
        self.config(self.route())
        (self.state / "routing.sqlite3").write_text("not a database")
        self.assertEqual(self.call()["reason"], "ledger_unavailable")
        self.assertEqual(router.delegate(self.state / "missing", "code_review", "", EXCERPTS, "x")["reason"],
                         "ledger_unavailable")
        self.post.assert_not_called()


class DirectTransport(unittest.TestCase):
    def test_official_https_or_numeric_loopback_only_and_no_redirects(self):
        for provider, constructor, host, port in [
            ("openai", "HTTPSConnection", "api.openai.com", 443),
            ("ollama", "HTTPConnection", "127.0.0.1", 11434),
        ]:
            with self.subTest(provider=provider), patch.object(http.client, constructor) as connection:
                conn = connection.return_value
                reply = conn.getresponse.return_value.__enter__.return_value
                reply.status = 302
                with patch.dict("os.environ", {"HTTPS_PROXY": "http://bad", "OLLAMA_HOST": "http://bad",
                                               "OPENAI_BASE_URL": "https://bad"}):
                    with self.assertRaises(ValueError):
                        router._post(provider, "/test", {"msg": "selected"}, 5, "test-key")
                connection.assert_called_once_with(host, port, timeout=5)
                conn.request.assert_called_once()
                headers = conn.request.call_args.kwargs["headers"]
                self.assertEqual(headers.get("Authorization"), "Bearer test-key" if provider == "openai" else None)
                reply.read.assert_not_called()
                conn.close.assert_called_once()

    def test_invalid_or_oversize_responses_do_not_escape_to_host(self):
        with patch.object(http.client, "HTTPConnection") as constructor:
            reply = constructor.return_value.getresponse.return_value.__enter__.return_value
            reply.status = 200
            for data in [b"", b"\xff", b"A" * (router._LIMIT + 1)]:
                reply.read.return_value = data
                with self.assertRaises(ValueError):
                    router._post("ollama", "/test", {}, 5)
                reply.read.assert_called_with(router._LIMIT + 1)

    def test_socket_is_interrupted_on_deadline(self):
        with (patch.object(http.client, "HTTPConnection") as constructor,
              patch.object(threading, "Timer") as timer):
            timer.side_effect = lambda delay, f: MagicMock(start=f)
            conn = constructor.return_value
            conn.request.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                router._post("ollama", "/test", {}, 5)
            conn.sock.shutdown.assert_called_once()
            conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
