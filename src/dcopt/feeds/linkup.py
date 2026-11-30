"""Ingest agent: ask Linkup one question per parameter and store each answer as a proposed Observation.

Linkup's /v1/search with outputType "structured" fills a JSON schema we pass and, with includeSources,
returns {"data": {...}, "sources": [...]}. The schema asks for the value, its unit, the date it applies
to, the URL that states it and the sentence that states it, which is everything the validator checks.
Docs: https://docs.linkup.so/api-reference/search/search.md. Cost: $0.006 per call at standard depth.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime

import requests

from dcopt.feeds.catalog import PARAMETERS, Parameter
from dcopt.feeds.observation import Observation

URL = "https://api.linkup.so/v1/search"
AGENT = "linkup-news"

SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean", "description": "true only if a source states the value explicitly"},
        "value": {"type": "number", "description": "the number as stated, converted to the requested unit"},
        "unit": {"type": "string", "description": "the unit of value, e.g. yen/L, yen/kWh, MW"},
        "as_of": {"type": "string", "description": "YYYY-MM-DD the value applies to (survey or publication date)"},
        "source_url": {"type": "string", "description": "the URL of the page that states the value"},
        "quote": {"type": "string", "description": "the sentence or table cell from that page, verbatim, "
                                                   "that states the value (keep the original language)"},
    },
    "required": ["found", "value", "unit", "as_of", "source_url", "quote"],
}


class LinkupError(RuntimeError):
    pass


def search(question: str, *, api_key: str, depth: str = "standard", session=requests, timeout: float = 120) -> dict:
    """One structured Linkup search. Returns {"data": {...}, "sources": [...]}."""
    body = {"q": question, "depth": depth, "outputType": "structured",
            "structuredOutputSchema": json.dumps(SCHEMA), "includeSources": True}
    r = session.post(URL, json=body, headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout)
    if r.status_code != 200:
        raise LinkupError(f"Linkup {r.status_code}: {r.text[:300]}")
    out = r.json()
    return out if "data" in out else {"data": out, "sources": []}


def ask(param: Parameter) -> str:
    """The question plus the answer format: the unit exactly as we store it, qualifiers in the quote.
    (A first live run returned units like "yen/18 L" and "MW IT load", which the validator rightly rejects.)"""
    return (f"{param.question} Convert the value to {param.unit} and set unit to exactly \"{param.unit}\". "
            "Put any qualifier (receiving capacity vs IT load, phase, region) in the quote, not in the unit. "
            "If no source states the value for exactly this subject, set found to false.")


def to_observation(param: Parameter, answer: dict, now: str) -> Observation | None:
    """The proposed Observation in a Linkup answer, or None if it found nothing usable."""
    data, sources = answer.get("data") or {}, answer.get("sources") or []
    if not data.get("found") or data.get("value") is None:
        return None
    url = (data.get("source_url") or "").strip() or next((s.get("url", "") for s in sources if s.get("url")), "")
    try:
        value = float(data["value"])
    except (TypeError, ValueError):
        return None
    return Observation(parameter=param.key, value=value, unit=str(data.get("unit", "")).strip(),
                       as_of=str(data.get("as_of", "")).strip()[:10], source_url=url,
                       quote=str(data.get("quote", "")).strip(), retrieved_utc=now, agent=AGENT)


def ingest(store, keys: list[str] | None = None, *, depth: str = "standard", api_key: str | None = None,
           session=requests, log=print) -> list[Observation]:
    """Ask about each parameter (all, or `keys`) and put the answers in the store as proposed."""
    api_key = api_key or os.environ.get("LINKUP_API_KEY")
    if not api_key:
        raise LinkupError("LINKUP_API_KEY is not set (put it in .env, which git ignores)")
    added = []
    for key in keys or list(PARAMETERS):
        param = PARAMETERS[key]
        now = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            obs = to_observation(param, search(ask(param), api_key=api_key, depth=depth, session=session), now)
        except LinkupError as e:
            log(f"  {key}: {e}")
            continue
        if obs is None:
            log(f"  {key}: nothing found")
            continue
        new = store.put(obs)
        log(f"  {key}: {obs.value:g} {obs.unit} as of {obs.as_of or '?'} from {obs.source_url or '?'}"
            f"{'' if new else ' (already known)'}")
        if new:
            added.append(obs)
    return added
