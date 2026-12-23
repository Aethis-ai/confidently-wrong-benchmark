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

import subprocess
import sys
import unittest
from pathlib import Path

import yaml
from aiohttp import web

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

    async def decide(self, request: web.Request) -> web.Response:
        body = await request.json()
        unknown = set(body) - {"ruleset_id", "field_values", "include_timing", *EXPENSIVE}
        if unknown:
            return web.json_response({"detail": f"unknown keys: {sorted(unknown)}"}, status=422)
        self.calls += 1
        self.units += 1 + 5 * sum(bool(body.get(option)) for option in EXPENSIVE)
        if self.limit is not None and self.units > self.limit:
            self.refused += 1
            return web.json_response(
                {"detail": f"Rate limit exceeded for anonymous use ({self.units}/{self.limit} per minute). Retry in 35s"},
                status=429,
                headers={"Retry-After": "35"},
            )
        decision = next(outcome for inputs, outcome in self.expected if inputs == body["field_values"])
        return web.json_response({"decision": decision, "fields_provided": 1, "fields_evaluated": 1})

    async def rulesets(self, request: web.Request) -> web.Response:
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
            import asyncio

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


class Pacing(unittest.IsolatedAsyncioTestCase):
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
            await pacer.wait()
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


if __name__ == "__main__":
    unittest.main()
