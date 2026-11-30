"""Validator agent: decide what happens to each proposed Observation.

    rejected  the claim is malformed, implausible or adds nothing: unknown parameter, wrong unit, outside
              the bounds, no https source, no or future as-of date, stale, or the accepted value again
    flagged   the claim may be right but a person must look: an older source disagrees with the accepted
              value, the quote is not on the cited page (or the page cannot be read, e.g. a PDF or
              spreadsheet), the quote does not contain the number, or the value moves more than the
              parameter's max_jump against the last accepted value
    accepted  everything above passed

Nothing here changes the model. Accepted values reach it only through data/feeds/observations.csv,
in a pull request a person merges.
"""
from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable
from datetime import date, timedelta

import requests

from dcopt.feeds.catalog import PARAMETERS, normalise_unit
from dcopt.feeds.observation import Observation, latest

AGENT = "validator"
USER_AGENT = "dcopt-feeds-validator/0.1 (research prototype)"
TEXT_TYPES = ("text/html", "text/plain", "application/xhtml", "application/json", "text/xml")

# fetch(url) -> (content_type, text) ; raises on network errors
Fetch = Callable[[str], tuple[str, str]]


def http_fetch(url: str, timeout: float = 30) -> tuple[str, str]:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    return ctype, (r.text if any(ctype.startswith(t) for t in TEXT_TYPES) else "")


def _norm(text: str) -> str:
    """Compare text the way a reader would: full-width to half-width, no tags, no spacing, no commas in numbers."""
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return re.sub(r"\s+", "", text).lower()


def _number_in(value: float, text: str) -> bool:
    forms = {f"{value:g}", f"{value:.1f}", f"{value:.2f}"} | ({str(int(value))} if value == int(value) else set())
    return any(re.search(rf"(?<![\d.]){re.escape(f)}(?![\d])", text) for f in forms)


def check(obs: Observation, accepted: list[Observation], *, today: date | None = None,
          fetch: Fetch | None = http_fetch) -> tuple[str, str]:
    """(status, reason) for one proposed Observation, given the accepted ones."""
    today = today or date.today()
    param = PARAMETERS.get(obs.parameter)
    if param is None:
        return "rejected", f"unknown parameter {obs.parameter!r}"
    if normalise_unit(obs.unit, param) is None:
        return "rejected", f"unit {obs.unit!r} is not {param.unit}"
    lo, hi = param.bounds
    if not lo <= obs.value <= hi:
        return "rejected", f"{obs.value:g} {param.unit} is outside the plausible range {lo:g}-{hi:g}"
    if not obs.source_url.startswith("https://"):
        return "rejected", "no https source URL"
    try:
        as_of = date.fromisoformat(obs.as_of)
    except ValueError:
        return "rejected", f"as-of date {obs.as_of!r} is not YYYY-MM-DD"
    if as_of > today:
        return "rejected", f"as-of date {as_of} is in the future"
    if as_of < today - timedelta(days=param.max_age_days):
        return "rejected", f"stale: as of {as_of}, older than {param.max_age_days} days"

    prev = latest(accepted, obs.parameter)
    if prev is not None:
        same = abs(obs.value - prev.value) < 1e-9
        if as_of <= date.fromisoformat(prev.as_of) and same:
            return "rejected", f"adds nothing: same value as the accepted observation {prev.id} of {prev.as_of}"
        if as_of < date.fromisoformat(prev.as_of):
            return "flagged", f"an older source ({as_of}) disagrees with the accepted {prev.value:g} of {prev.as_of}"

    quote = _norm(obs.quote)
    if not quote:
        return "flagged", "no quote to check"
    if not _number_in(obs.value, quote):
        return "flagged", f"the quote does not contain {obs.value:g}"
    if fetch is None:
        return "flagged", "quote not checked (fetching disabled)"
    try:
        ctype, page = fetch(obs.source_url)
    except Exception as e:  # noqa: BLE001 - any failure to read the page means a person checks it
        return "flagged", f"could not read the source page: {type(e).__name__}"
    if not page:
        return "flagged", f"source is {ctype or 'not text'}; check the quote by hand"
    if quote not in _norm(page):
        return "flagged", "the quote is not on the cited page"

    if prev is not None and prev.value:
        jump = (obs.value - prev.value) / prev.value
        if abs(jump) > param.max_jump:
            return "flagged", f"{jump:+.0%} against the accepted {prev.value:g} of {prev.as_of} (limit {param.max_jump:.0%})"
    return "accepted", "unit, range, date and quote checked" + (f"; {prev.value:g} -> {obs.value:g}" if prev else "")


def validate(store, *, today: date | None = None, fetch: Fetch | None = http_fetch, log=print) -> dict[str, int]:
    """Review every proposed Observation in the store, oldest as-of first, so each sees the ones before it."""
    everything = store.all()
    accepted = [o for o in everything if o.status == "accepted"]
    counts = {"accepted": 0, "rejected": 0, "flagged": 0}
    for obs in sorted((o for o in everything if o.status == "proposed"), key=lambda o: (o.as_of, o.retrieved_utc)):
        status, reason = check(obs, accepted, today=today, fetch=fetch)
        store.set_status(obs, status, reason, AGENT)
        counts[status] += 1
        if status == "accepted":
            accepted.append(obs.with_status(status, reason, AGENT))
        log(f"  {status:8} {obs.parameter} = {obs.value:g} {obs.unit} ({obs.as_of}): {reason}")
    return counts


def drift(accepted: list[Observation]) -> list[dict]:
    """For each parameter: the value the model uses and the latest accepted value."""
    rows = []
    for key, param in PARAMETERS.items():
        model = param.model_value()
        obs = latest(accepted, key)
        change = None if obs is None or not model else (obs.value - model) / model
        rows.append({"parameter": key, "unit": param.unit, "model": model, "model_basis": param.model_basis,
                     "latest": None if obs is None else obs.value, "as_of": None if obs is None else obs.as_of,
                     "source": None if obs is None else obs.source_url, "change": change})
    return rows
