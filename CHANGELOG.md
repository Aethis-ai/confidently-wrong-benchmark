# Changelog

## Unreleased

- `run_engine_tests.py` now costs one unit per scenario instead of 11, so the two quick-start commands cost 142 units instead of 1,562. Traces, explanations and timing moved behind `--rich`.
- Both scripts pace keyless runs under the anonymous limit of 20 units a minute, and stop at the first HTTP 429 instead of retrying. `run_engine_tests.py` reports what was not run and exits with code 3.
- `run_llm_comparison.py` shows a partly answered engine row as incomplete and exits non-zero, and describes a complete one as "by construction" instead of giving a percentage.
- A ruleset catalogue that does not answer gives a clear message instead of a traceback.
- `run_llm_comparison.py`: the engine column works again. It was calling a retired endpoint and sending a retired field name.
- The LegalBench runners work with the current API: they send `ruleset_id` instead of a retired field name, read `AETHIS_API_KEY` and `AETHIS_API_URL` (default `https://api.aethis.ai`) instead of a local address and a placeholder key, and report facts the API refuses as engine errors. Recorded results are unchanged; LegalBench was not rerun.
- At HTTP 429 the LegalBench runners wait if the limit clears within two minutes, and otherwise stop with exit code 3 and write no output file. Keyless calls are paced. The documented commands write to `rerun/`, not over the recorded results.
- The READMEs state the anonymous limits, and say that the LegalBench result is for a pipeline using Claude Sonnet 4.6 to extract facts.
- Removed `results/performance.md`: its speed and cost figures were not supported by a published measurement.
- Install instructions use uv only.
- No scenarios, expected values, benchmark numbers or paper text changed.

## 3.13.2

- Restored the PDF from the revised text and references. The paper uses the same name for the Eligibility Module throughout. Benchmark results are unchanged.

## 3.13.1

- Neutral dataset labels and source citations in the README, dataset metadata and
  source notes, and the paper text and references.
- The paper is published as Markdown source only; the PDF copy is removed until it is regenerated.
- No scenarios, expected values or benchmark numbers changed.

## 3.13.0

- Paper v3.13.0 published. Earlier history is in git.
