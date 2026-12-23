#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pyyaml>=6.0", "aiohttp>=3.9", "rich>=13.0", "openai>=1.0", "anthropic>=0.40"]
# ///
"""
Check what the benchmark scripts spend on the public API, against a local mock.

The mock meters requests the way api.aethis.ai meters anonymous callers: one unit
per decision, plus five for each expensive option, and refused calls count too.
Nothing here touches the network.

    uv run test_rate_limits.py
"""

import asyncio
import io
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml
from aiohttp import web
from rich.console import Console

HERE = Path(__file__).resolve().parent
DATASET = HERE.parent / "dataset"
sys.path.insert(0, str(HERE))

import run_engine_tests as engine  # noqa: E402
import run_llm_comparison as llm  # noqa: E402

EXPENSIVE = ("no_cache", "include_trace", "include_explanation")
QUICK_START = {"spacecraft-crew-certification": 68, "construction-all-risks": 74}


def scenarios(name: str) -> list:
    return yaml.safe_load((DATASET / name / "scenarios.yaml").read_text())["tests"]


class MockApi:
    """Answers every scenario correctly until the unit limit is passed."""

    def __init__(self, tests: list, limit: int | None = None):
        self.expected = [(t["inputs"], t["expect"]["outcome"]) for t in tests]
        self.limit = limit
        self.units = 0
        self.calls = 0
        self.refused = 0
        self.arrivals: list[float] = []
        self.first_delay = 0.0
        self.catalogue_delay = 0.0
        self.refusal: dict | None = None
        self._door = asyncio.Lock()

    async def decide(self, request: web.Request) -> web.Response:
        body = await request.json()
        unknown = set(body) - {"ruleset_id", "field_values", "include_timing", *EXPENSIVE}
        if unknown:
            return web.json_response({"detail": f"unknown keys: {sorted(unknown)}"}, status=422)
        # Like a slow connection: whatever arrives while the first call is held waits behind it.
        async with self._door:
            if not self.arrivals and self.first_delay:
                await asyncio.sleep(self.first_delay)
            self.arrivals.append(time.monotonic())
        self.calls += 1
        self.units += 1 + 5 * sum(bool(body.get(option)) for option in EXPENSIVE)
        if self.limit is not None and self.units > self.limit:
            self.refused += 1
            return web.json_response(
                self.refusal or {"detail": f"Rate limit exceeded for anonymous use ({self.units}/{self.limit} per minute). Retry in 35s"},
                status=429,
                headers={"Retry-After": "35"},
            )
        decision = next(outcome for inputs, outcome in self.expected if inputs == body["field_values"])
        return web.json_response({"decision": decision, "fields_provided": 1, "fields_evaluated": 1})

    async def rulesets(self, request: web.Request) -> web.Response:
        await asyncio.sleep(self.catalogue_delay)
        return web.json_response(
            [{"ruleset_id": f"{name}:mock", "section_id": name} for name in QUICK_START]
        )

    async def __aenter__(self) -> "MockApi":
        app = web.Application()
        app.router.add_post("/api/v1/public/decide", self.decide)
        app.router.add_get("/api/v1/public/rulesets", self.rulesets)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc) -> None:
        await self.runner.cleanup()


class EngineRunner(unittest.IsolatedAsyncioTestCase):
    async def test_quick_start_costs_one_unit_per_scenario(self):
        total = 0
        for name, count in QUICK_START.items():
            async with MockApi(scenarios(name)) as api:
                passed, failed = await engine.run_domain(api.url, DATASET / name, quiet=True)
            self.assertEqual((passed, failed), (count, 0))
            self.assertEqual(api.units, count)
            total += api.units
        self.assertEqual(total, 142)

    async def test_rich_costs_eleven_units_per_scenario(self):
        name = "spacecraft-crew-certification"
        async with MockApi(scenarios(name)) as api:
            await engine.run_domain(api.url, DATASET / name, quiet=True, rich=True)
        self.assertEqual(api.units, 68 * 11)

    async def test_first_429_stops_the_run(self):
        name = "spacecraft-crew-certification"
        async with MockApi(scenarios(name), limit=20) as api:
            with self.assertRaises(engine.RateLimited) as stopped:
                await engine.run_domain(api.url, DATASET / name, quiet=True, sequential=True)
        self.assertEqual((api.calls, api.refused), (21, 1))
        self.assertIn("Retry in 35s", str(stopped.exception))

    async def test_first_429_stops_a_parallel_run(self):
        # Requests already in flight may also be refused, but nothing new starts.
        name = "spacecraft-crew-certification"
        async with MockApi(scenarios(name), limit=20) as api:
            with self.assertRaises(engine.RateLimited):
                await engine.run_domain(api.url, DATASET / name, quiet=True, concurrency=5)
        self.assertLessEqual(api.refused, 5)

    async def test_command_line_reports_the_stop(self):
        name = "spacecraft-crew-certification"
        async with MockApi(scenarios(name), limit=20) as api:
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(HERE / "run_engine_tests.py"), str(DATASET / name),
                "--url", api.url, "--sequential", "--quiet",
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            output = (await process.communicate())[0].decode()
        self.assertEqual(process.returncode, 3, output)
        self.assertIn("20 passed, 0 failed, 48 not run", output)
        self.assertIn("AETHIS_API_KEY", output)
        self.assertNotIn("Traceback", output)


    async def test_refusal_with_a_key_shows_the_api_message(self):
        name = "spacecraft-crew-certification"
        async with MockApi(scenarios(name), limit=0) as api:
            api.refusal = {"detail": {"error": "rate_limit_exceeded", "message": "Quota exceeded for 'decide'."}}
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(HERE / "run_engine_tests.py"), str(DATASET / name),
                "--url", api.url, "--api-key", "test-key", "--quiet",
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            output = (await process.communicate())[0].decode()
        self.assertEqual(process.returncode, 3, output)
        self.assertIn("Quota exceeded for 'decide'.", output)
        self.assertNotIn("Set AETHIS_API_KEY", output)

    async def test_slow_catalogue_gives_a_clear_message(self):
        output = io.StringIO()
        name = "spacecraft-crew-certification"
        with mock.patch.object(engine, "CATALOGUE_TIMEOUT", 0.1, create=True), \
                mock.patch.object(engine, "console", Console(file=output, width=200)):
            async with MockApi(scenarios(name)) as api:
                api.catalogue_delay = 0.5
                for discover in (
                    engine.run_domain(api.url, DATASET / name, quiet=True),
                    llm.discover_bundle(api.url, name),
                ):
                    with self.assertRaises(SystemExit):
                        await discover
        self.assertEqual(output.getvalue().count("Could not read the ruleset catalogue"), 2)
        self.assertEqual(api.calls, 0)


class Pacing(unittest.IsolatedAsyncioTestCase):
    async def paced_run(self, api: MockApi, interval: float):
        # The mock is on localhost, which is never paced, so set the interval directly.
        name = "spacecraft-crew-certification"
        with mock.patch.object(engine, "request_interval", return_value=interval), \
                mock.patch.object(engine, "load_canonical_bundle_id", return_value="mock"):
            return await engine.run_domain(api.url, DATASET / name, quiet=True)

    async def test_a_refused_paced_run_ends_at_once(self):
        async with MockApi(scenarios("spacecraft-crew-certification"), limit=0) as api:
            started = time.monotonic()
            with self.assertRaises(engine.RateLimited):
                await self.paced_run(api, interval=0.2)
            elapsed = time.monotonic() - started
        self.assertEqual(api.calls, 1)
        self.assertLess(elapsed, 0.2)

    async def test_requests_held_behind_a_slow_first_one_do_not_land_together(self):
        async with MockApi(scenarios("spacecraft-crew-certification")) as api:
            api.first_delay = 0.4
            await self.paced_run(api, interval=0.05)
        gaps = [later - earlier for earlier, later in zip(api.arrivals, api.arrivals[1:])]
        self.assertEqual(len(gaps), 67)
        self.assertGreaterEqual(min(gaps), 0.045)

    def test_only_keyless_calls_to_the_public_api_are_paced(self):
        self.assertGreater(engine.request_interval("https://api.aethis.ai", None, 1), 3.0)
        self.assertEqual(engine.request_interval("https://api.aethis.ai", "a-key", 1), 0)
        self.assertEqual(engine.request_interval("http://localhost:8080", None, 1), 0)

    async def test_requests_are_spaced_out(self):
        now, slept = [0.0], []

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds

        pacer = engine.Pacer(3.2, clock=lambda: now[0], sleep=sleep)
        starts = []
        for _ in range(68):
            async with pacer.turn([]):
                starts.append(now[0])
        for start in starts:
            self.assertLessEqual(sum(start <= s < start + 60 for s in starts), 20)

    async def test_a_run_that_cannot_fit_in_an_hour_is_refused_before_any_call(self):
        with self.assertRaises(engine.RateLimited) as refused:
            engine.check_hourly_budget("https://api.aethis.ai", None, cases=68, cost=11)
        self.assertIn("748", str(refused.exception))
        engine.check_hourly_budget("https://api.aethis.ai", None, cases=74, cost=1)


class ComparisonEngineColumn(unittest.IsolatedAsyncioTestCase):
    async def test_engine_answers_every_scenario(self):
        name = "construction-all-risks"
        tests = scenarios(name)
        async with MockApi(tests) as api:
            ruleset_id = await llm.discover_bundle(api.url, name)
            answers = await llm.ask_engine_all(api.url, ruleset_id, tests)
        self.assertEqual(answers, [t["expect"]["outcome"] for t in tests])
        self.assertEqual(api.units, 74)

    async def test_429_leaves_the_rest_not_run(self):
        name = "construction-all-risks"
        tests = scenarios(name)
        async with MockApi(tests, limit=20) as api:
            answers = await llm.ask_engine_all(api.url, "mock", tests)
        self.assertEqual(api.refused, 1)
        self.assertEqual(answers[20:], ["not run"] * 54)

    async def run_comparison(self, limit: int | None) -> tuple[str, int]:
        """The whole command, with the paid model calls replaced by correct answers."""
        name = "construction-all-risks"
        tests = scenarios(name)

        async def model_answers(*args, **kwargs) -> list:
            return [[t["expect"]["outcome"]] for t in tests]

        output, code = io.StringIO(), 0
        async with MockApi(tests, limit=limit) as api:
            argv = ["run_llm_comparison.py", str(DATASET / name), "--models", "a-model", "--url", api.url]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(llm, "_check_keys", return_value=None), \
                    mock.patch.object(llm, "evaluate_model_all_tests", model_answers), \
                    mock.patch.object(llm, "console", Console(file=output, width=200)):
                try:
                    await llm.async_main()
                except SystemExit as stop:
                    code = stop.code
        return output.getvalue(), code

    @staticmethod
    def summary_row(output: str) -> str:
        return next(line for line in output.splitlines() if "Aethis Engine" in line and "vs" not in line)

    async def test_partial_engine_run_is_incomplete(self):
        output, code = await self.run_comparison(limit=20)
        row = self.summary_row(output)
        self.assertEqual(code, 3)
        self.assertIn("incomplete: 20 of 74 answered", row)
        self.assertNotIn("100%", row)

    async def test_full_engine_run_is_not_presented_as_a_model_score(self):
        output, code = await self.run_comparison(limit=None)
        row = self.summary_row(output)
        self.assertEqual(code, 0)
        self.assertIn("74/74", row)
        self.assertIn("by construction", row)
        self.assertNotIn("100%", row)


if __name__ == "__main__":
    unittest.main()
