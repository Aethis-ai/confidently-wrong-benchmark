#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["datasets>=2.14", "requests>=2.28"]
# ///
"""Replay the recorded facts through each runner's own engine call.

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
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

LEGALBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LEGALBENCH / "domains" / "_lib"))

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


if __name__ == "__main__":
    unittest.main()
