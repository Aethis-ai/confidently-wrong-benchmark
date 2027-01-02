"""The one call the LegalBench runners make to the Aethis decision API."""
from __future__ import annotations

import os

import requests

ENGINE_URL = os.environ.get("AETHIS_API_URL", "https://api.aethis.ai")
API_KEY = os.environ.get("AETHIS_API_KEY", "")


def decide(engine_url: str, api_key: str, ruleset_id: str, field_values: dict) -> dict:
    """Return the API's decision, or {"error": ...} if it did not evaluate the facts.

    Facts the API refuses come back as HTTP 200 with `field_errors` and the
    decision "undetermined". That is a failed call, not an answer to score.
    """
    r = requests.post(
        f"{engine_url.rstrip('/')}/api/v1/public/decide",
        json={"ruleset_id": ruleset_id, "field_values": field_values},
        headers={"X-API-Key": api_key} if api_key else {},
        timeout=30,
    )
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    body = r.json()
    if body.get("field_errors"):
        return {"error": f"field_errors: {body['field_errors']}"}
    return body
