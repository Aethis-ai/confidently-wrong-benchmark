# Benchmark Scripts

Scripts to reproduce the results from the paper.

## Two evaluation paths

**Paper benchmark (full scenarios).** The results in the paper are produced by compiling gold-standard rule fixtures locally using the Aethis eligibility engine. The fixture-based benchmark is not included in this public repo because it requires the engine's compilation pipeline. The scenarios and source legislation are published in `dataset/` as the research artifact.

**Public API spot-check.** The scripts below call the Aethis public API (`api.aethis.ai`) to verify scenarios against deployed rule bundles. The public API bundles are LLM-authored (not the hand-coded gold-standard fixtures), so results may differ on edge cases.

## Engine accuracy tests (public API)

Tests against deployed bundles on the public API. The two domains below work without an API key, within the [anonymous limits](#anonymous-limits).

```bash
# 68 scenarios, 68 units
uv run run_engine_tests.py ../dataset/spacecraft-crew-certification/

# 74 scenarios, 74 units
uv run run_engine_tests.py ../dataset/construction-all-risks/

# With explanations, traces and timing: 11 units per scenario, so set a key first
export AETHIS_API_KEY=ak_...
uv run run_engine_tests.py ../dataset/construction-all-risks/ --rich
```

The public catalogue has no ruleset for the other three domains (`life-in-the-uk`, `english-language` and `benefits-entitlement`), so running them, or `--all`, stops with "No bundle found" unless your key can see a matching ruleset.

Options:
- `--concurrency N` / `-c N` — max concurrent API requests (default: 5)
- `--sequential` — run tests one at a time instead of in parallel
- `--rich` — ask for explanations, traces and timing (11 units per scenario instead of 1)
- `--no-cache` — bypass server caches (5 extra units per scenario)
- `--all` — run all domain directories found under the given path
- `--quiet` / `-q` — minimal output (pass/fail only)
- `--api-key KEY` — API key for authenticated access, or set `AETHIS_API_KEY` env var

### Anonymous limits

Without a key, `api.aethis.ai` allows each IP address 20 units a minute, 300 an hour and 2,000 a day. A plain decision costs 1 unit. A trace, an explanation and a cache bypass cost 5 more each. Refused requests count too.

- A keyless run sends one request at a time, paced to stay under 20 units a minute, so the two domains above take about 4 minutes each. `--concurrency` does not make it faster.
- A keyless run that needs more than 300 units is refused before anything is sent. That rules out `--rich` without a key.
- At the first `HTTP 429` the run stops, prints how many scenarios passed, failed and were not run, repeats the API's message on how long to wait, and exits with code 3. It does not retry.

Set `AETHIS_API_KEY` to use your own allowance with no pacing (any non-anonymous key works; `aethis login` will create one).

`uv run test_rate_limits.py` checks all of this against a local mock, without calling the API.

## LLM comparison

Compares frontier LLM answers against the deterministic engine on the same test cases. Requires `OPENAI_API_KEY` and/or `ANTHROPIC_API_KEY`. The engine column costs one unit per scenario under the same [anonymous limits](#anonymous-limits), and any scenario refused is shown as "not run" rather than as a wrong answer. If the engine did not answer every scenario, its row says "incomplete" and the command exits with a non-zero code. A complete engine row says "by construction" instead of a percentage, because it is not a measured accuracy.

```bash
# Single run, default models
uv run run_llm_comparison.py ../dataset/construction-all-risks/

# Consistency check (3 runs per test)
uv run run_llm_comparison.py ../dataset/construction-all-risks/ --runs 3

# Specific models
uv run run_llm_comparison.py ../dataset/construction-all-risks/ --models gpt-5.4 claude-sonnet-4-6

# Ordering sensitivity (randomise field order per run)
uv run run_llm_comparison.py ../dataset/construction-all-risks/ --runs 3 --shuffle
```

Options:
- `--models MODEL [MODEL ...]` — models to test (default: gpt-5.4, gpt-5-mini, claude-opus-4-6, claude-sonnet-4-6)
- `--runs N` — runs per test per model (default: 1, try 3 for consistency)
- `--concurrency N` / `-c N` — max concurrent LLM requests per model (default: 10)
- `--sequential` — run tests one at a time
- `--shuffle` — randomise field order in prompts per run (tests ordering sensitivity)

## Requirements

[uv](https://docs.astral.sh/uv/). Each script declares its own dependencies (PEP 723), so there is nothing to install first:

```bash
uv run run_engine_tests.py ../dataset/spacecraft-crew-certification/
```
