#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["datasets>=2.14", "requests>=2.28"]
# ///
"""Replay the recorded facts through each runner's own engine call, and check
what happens at a rate limit.

    uv run tools/test_engine_client.py

A local mock stands in for the API. Like the live API it refuses unknown request
fields (422) and unknown keys (401), and answers refused facts with HTTP 200,
"undetermined" and `field_errors`. It knows only the recorded facts and the
decision recorded for them, so this tests the request and how the answer is
read. It does not evaluate any rule, and calls no model and no live service.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, Callable
from unittest import mock

import requests

LEGALBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LEGALBENCH / "domains" / "_lib"))

import engine_client  # noqa: E402
import single_clause_runner  # noqa: E402

KEY = "a-valid-key"
# The request fields the live API accepts (openapi.json, DecideRequest, 2 January 2027).
ACCEPTED = {
    "caller_ref", "exclude_fields", "field_values", "gather_after_not_eligible",
    "include_choice_context", "include_composed_explanation", "include_explanation",
    "include_graph_overlay", "include_optimal_path", "include_requirement_context",
    "include_timing", "include_trace", "inquiry_context", "no_cache", "release_id",
    "rulebook_id", "ruleset_id",
}

Recorded = dict[tuple[str, str], str]


def facts_key(field_values: dict[str, Any]) -> str:
    return json.dumps(field_values, sort_keys=True)


def recorded_cases(domain: Path, ruleset_id: str) -> list[dict[str, Any]]:
    """Every recorded engine case for the ruleset this domain's runner calls."""
    cases: list[dict[str, Any]] = []
    for path in sorted((domain / "results").glob("*.json")):
        data = json.loads(path.read_text())
        if isinstance(data, dict) and data.get("bundle_id") == ruleset_id:
            cases += [c for c in data["per_case"] if "decision" in c and "field_values" in c]
    return cases


def mock_api(recorded: Recorded) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, answer = self.answer(body)
            payload = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def answer(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            if self.path != "/api/v1/public/decide":
                return 404, {"detail": "Not Found"}
            unknown = sorted(set(body) - ACCEPTED)
            if unknown:
                return 422, {"detail": [{"type": "extra_forbidden", "loc": ["body", unknown[0]]}]}
            if self.headers.get("X-API-Key") != KEY:
                return 401, {"detail": {"error": "unauthorized"}}
            decision = recorded.get((body["ruleset_id"], facts_key(body["field_values"])))
            return 200, {
                "decision_id": "dec_mock", "ruleset_id": body["ruleset_id"],
                "decision": decision or "undetermined",
                "field_errors": None if decision else {"field": "Invalid value"},
                "undetermined_reason": None if decision else "input_errors",
            }

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def load_runner(domain: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(domain.name.replace("-", "_"), domain / "run.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReplayRecordedFacts(unittest.TestCase):
    recorded: Recorded = {}
    domains: list[tuple[Path, str, list[dict[str, Any]]]] = []

    @classmethod
    def setUpClass(cls) -> None:
        for domain in sorted((LEGALBENCH / "domains").glob("legalbench-*")):
            ruleset_id = json.loads((domain / ".aethis/state.json").read_text())["bundle_id"]
            cases = recorded_cases(domain, ruleset_id)
            cls.domains.append((domain, ruleset_id, cases))
            for case in cases:
                key = (ruleset_id, facts_key(case["field_values"]))
                # The same facts must always have had the same decision.
                assert cls.recorded.setdefault(key, case["decision"]) == case["decision"], key
        cls.server = mock_api(cls.recorded)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def engine_call(self, domain: Path, ruleset_id: str) -> Callable[[str, dict], dict]:
        """The call this domain's run.py makes, whether its own or the shared runner's."""
        module = load_runner(domain)
        if hasattr(module, "decide"):
            return lambda key, facts: module.decide(self.url, key, facts)
        self.assertIs(module.run, single_clause_runner.run)
        return lambda key, facts: single_clause_runner.decide(self.url, key, ruleset_id, facts)

    def test_every_runner_reads_back_the_recorded_decision(self) -> None:
        self.assertEqual(len(self.domains), 15)
        for domain, ruleset_id, cases in self.domains:
            with self.subTest(domain.name):
                self.assertTrue(cases)
                call = self.engine_call(domain, ruleset_id)
                expected = {facts_key(c["field_values"]): c for c in cases}
                for case in expected.values():
                    answer = call(KEY, case["field_values"])
                    self.assertNotIn("error", answer)
                    self.assertEqual(answer["decision"], case["decision"])
                print(f"  {domain.name}: {len(cases)} recorded cases, {len(expected)} distinct")

    def test_refused_facts_and_refused_keys_are_errors(self) -> None:
        for domain, ruleset_id, cases in self.domains:
            with self.subTest(domain.name):
                call = self.engine_call(domain, ruleset_id)
                self.assertIn("field_errors", call(KEY, {"not_a_field": True})["error"])
                self.assertIn("HTTP 401", call("test", cases[0]["field_values"])["error"])


class RateLimits(unittest.TestCase):
    """HTTP 429 and pacing, with the network and the clock replaced."""

    def setUp(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self.sent_at: list[float] = []
        self.replies: list[tuple[int, str]] = []  # (status, Retry-After); then 200s
        clock = mock.Mock(sleep=self.sleep, monotonic=lambda: self.now)
        for patcher in (mock.patch.object(engine_client, "time", clock),
                        mock.patch.object(engine_client.requests, "post", self.post),
                        mock.patch.object(engine_client, "_next_keyless_request", 0.0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if seconds:
            self.slept.append(seconds)

    def post(self, *args: Any, **kwargs: Any) -> requests.Response:
        self.sent_at.append(self.now)
        status, retry_after = self.replies.pop(0) if self.replies else (200, "")
        reply = requests.Response()
        reply.status_code = status
        reply._content = json.dumps({"decision": "eligible"} if status == 200 else {"detail": "limit"}).encode()
        if retry_after:
            reply.headers["Retry-After"] = retry_after
        return reply

    def decide(self, key: str = KEY, url: str = "https://api.aethis.ai") -> dict:
        return engine_client.decide(url, key, "a-ruleset", {})

    def test_a_short_limit_is_waited_out(self) -> None:
        self.replies = [(429, "35"), (429, "2")]
        self.assertEqual(self.decide()["decision"], "eligible")
        self.assertEqual(self.slept, [35, 2])

    def test_a_limit_that_will_not_clear_ends_the_run(self) -> None:
        for name, replies, sent in [("an hour", [(429, "3600")], 1), ("no time given", [(429, "")], 1),
                                    ("still refused", [(429, "60")] * 9, 4)]:
            with self.subTest(name):
                self.replies, self.sent_at = list(replies), []
                with self.assertRaises(SystemExit) as stopped:
                    self.decide()
                self.assertEqual(stopped.exception.code, 3)
                self.assertEqual(len(self.sent_at), sent)

    def test_only_keyless_calls_to_the_public_api_are_paced(self) -> None:
        for name, key, url, paced in [("keyless", "", "https://api.aethis.ai", True),
                                      ("with a key", KEY, "https://api.aethis.ai", False),
                                      ("own engine", "", "http://127.0.0.1:8080", False)]:
            with self.subTest(name):
                self.sent_at = []
                for _ in range(21):
                    self.decide(key, url)
                # The API allows 20 a minute, so the 21st must come over a minute after the 1st.
                self.assertEqual(self.sent_at[20] - self.sent_at[0] > 60, paced)

    def test_a_stopped_run_writes_no_output(self) -> None:
        runner = load_runner(LEGALBENCH / "domains" / "legalbench-diversity-1")
        text = "James is from Arizona. Lucas is from Ohio. James sues Lucas for negligence for $64,000."
        rows = [{"index": i, "text": text, "answer": "No"} for i in range(2)]
        data = mock.MagicMock()
        data.__getitem__.return_value.__len__.return_value = 2
        data.__getitem__.return_value.select.return_value = rows
        self.replies = [(200, ""), (429, "3600")]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.json"
            argv = ["run.py", "--api-key", KEY, "--output", str(output)]
            with mock.patch.object(runner, "load_dataset", return_value=data), \
                    mock.patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as stopped:
                runner.main()
            self.assertEqual(stopped.exception.code, 3)
            self.assertEqual(len(self.sent_at), 2)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
