"""The one call the LegalBench runners make to the Aethis decision API."""
from __future__ import annotations

import os
import sys
import time
from urllib.parse import urlparse

import requests

ENGINE_URL = os.environ.get("AETHIS_API_URL", "https://api.aethis.ai")
API_KEY = os.environ.get("AETHIS_API_KEY", "")

KEYLESS_INTERVAL = 3.2  # seconds; keeps a keyless run under 20 requests a minute
LONGEST_WAIT = 120      # seconds; a minute limit clears within this, an hour or day limit does not
MAX_WAITS = 3           # for one request
EXIT_RATE_LIMITED = 3

_next_keyless_request = 0.0


def _post(engine_url: str, api_key: str, body: dict) -> requests.Response:
    """Send one request. Keyless requests to the public API are spaced out."""
    global _next_keyless_request
    keyless = not api_key and urlparse(engine_url).hostname == "api.aethis.ai"
    if keyless:
        time.sleep(max(0.0, _next_keyless_request - time.monotonic()))
    try:
        return requests.post(
            f"{engine_url.rstrip('/')}/api/v1/public/decide",
            json=body,
            headers={"X-API-Key": api_key} if api_key else {},
            timeout=30,
        )
    finally:
        if keyless:
            _next_keyless_request = time.monotonic() + KEYLESS_INTERVAL


def decide(engine_url: str, api_key: str, ruleset_id: str, field_values: dict) -> dict:
    """Return the API's decision, or {"error": ...} if it did not evaluate the facts.

    Facts the API refuses come back as HTTP 200 with `field_errors` and the
    decision "undetermined". That is a failed call, not an answer to score.

    On HTTP 429 this waits as long as the API asks, if that is short. Otherwise
    it ends the run with exit code 3, before any output file is written, so a
    rate limit never turns into a score.
    """
    body = {"ruleset_id": ruleset_id, "field_values": field_values}
    r = _post(engine_url, api_key, body)
    for _ in range(MAX_WAITS):
        wait = r.headers.get("Retry-After", "")
        if r.status_code != 429 or not wait.isdigit() or int(wait) > LONGEST_WAIT:
            break
        print(f"  Rate limited. Waiting {wait}s, as the API asks.", file=sys.stderr)
        time.sleep(int(wait))
        r = _post(engine_url, api_key, body)
    if r.status_code == 429:
        print(f"Stopped: rate limited, and no output was written. The API said: {r.text[:300]}\n"
              "Run the same command again later. Facts a model has already extracted are cached.",
              file=sys.stderr)
        raise SystemExit(EXIT_RATE_LIMITED)
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    answer = r.json()
    if answer.get("field_errors"):
        return {"error": f"field_errors: {answer['field_errors']}"}
    return answer
