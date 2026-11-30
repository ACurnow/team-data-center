"""Data agents (dcopt.feeds): the catalog, the Linkup mapping, the validator's rules, both stores and
the committed feed. No network: Linkup, web pages and Neo4j are replaced by fakes."""
from __future__ import annotations

import json
from datetime import date

import pytest

from dcopt.feeds import FEED_CSV
from dcopt.feeds import linkup as L
from dcopt.feeds.catalog import PARAMETERS, normalise_unit
from dcopt.feeds.observation import Observation, latest, read_csv, write_csv
from dcopt.feeds.store import FileStore, Neo4jStore
from dcopt.feeds.validate import check, drift, validate

TODAY = date(2026, 11, 25)
KERO = "kerosene_hokkaido_yen_l"
PAGE = "https://www.enecho.meti.go.jp/statistics/petroleum_and_lpgas/pl007/results.html"


def obs(value=160.1, *, unit="円/L", as_of="2026-11-23", url=PAGE, quote="北海道 灯油 店頭 160.1円", param=KERO,
        status="proposed"):
    return Observation(param, value, unit, as_of, url, quote, "2026-11-25T00:00:00+00:00", "test", status)


def page_with(text):
    return lambda url: ("text/html", f"<html><body><td>{text}</td></body></html>")


ACCEPTED = [obs(156.8, as_of="2026-11-16", quote="", status="accepted")]


# ------------------------------------------------------------------------------------------ catalog
@pytest.mark.parametrize("key", sorted(PARAMETERS))
def test_every_parameter_is_complete_and_its_model_value_is_in_bounds(key):
    p = PARAMETERS[key]
    lo, hi = p.bounds
    assert lo < hi and 0 < p.max_jump and p.max_age_days > 0 and p.question.strip()
    assert lo <= p.model_value() <= hi, key
    assert normalise_unit(p.unit, p) == p.unit


def test_unit_aliases():
    p = PARAMETERS[KERO]
    assert normalise_unit("円/L", p) == "yen/L" and normalise_unit("JPY / L", p) == "yen/L"
    assert normalise_unit("yen/kWh", p) is None


# -------------------------------------------------------------------------------------- observation
def test_id_is_stable_and_ignores_review_fields():
    a = obs()
    assert a.id == obs().id == a.with_status("accepted", "ok", "v").id
    assert a.id != obs(160.2).id


def test_csv_round_trip(tmp_path):
    path = tmp_path / "f.csv"
    write_csv(path, [obs(), obs(155.0, as_of="2026-11-09")])
    back = read_csv(path)
    assert {o.id for o in back} == {obs().id, obs(155.0, as_of="2026-11-09").id}
    assert latest([o.with_status("accepted", "", "v") for o in back], KERO).value == 160.1


# --------------------------------------------------------------------------------------- validator
def test_a_good_observation_is_accepted():
    status, reason = check(obs(), ACCEPTED, today=TODAY, fetch=page_with("北海道 灯油 店頭 160.1円"))
    assert status == "accepted", reason


def test_full_width_digits_and_spacing_still_match_the_page():
    status, reason = check(obs(quote="北海道灯油店頭160.1円"), ACCEPTED, today=TODAY,
                           fetch=page_with("北海道　灯油　店頭　１６０.１円"))
    assert status == "accepted", reason


@pytest.mark.parametrize("o, why", [
    (obs(param="nope"), "unknown parameter"),
    (obs(unit="USD/gal"), "unit"),
    (obs(999.0, quote="999"), "outside"),
    (obs(url="http://example.com"), "https"),
    (obs(as_of="23/11/2026"), "YYYY-MM-DD"),
    (obs(as_of="2026-12-01"), "future"),
    (obs(as_of="2025-01-01"), "stale"),
    (obs(156.8, as_of="2026-11-16", quote="156.8"), "adds nothing"),
])
def test_rejections(o, why):
    status, reason = check(o, ACCEPTED, today=TODAY, fetch=page_with(o.quote))
    assert status == "rejected" and why in reason, reason


@pytest.mark.parametrize("o, fetch, why", [
    (obs(), page_with("something else entirely"), "not on the cited page"),
    (obs(quote="北海道の灯油価格"), page_with("北海道の灯油価格"), "does not contain"),
    (obs(), lambda url: ("application/pdf", ""), "by hand"),
    (obs(), None, "fetching disabled"),
    (obs(200.0, quote="200円"), page_with("200円"), "limit"),
    (obs(150.0, as_of="2026-11-09", quote="150円"), page_with("150円"), "older source"),
])
def test_flags(o, fetch, why):
    status, reason = check(o, ACCEPTED, today=TODAY, fetch=fetch)
    assert status == "flagged" and why in reason, reason


def test_unreadable_page_is_flagged_not_crashing():
    def boom(url):
        raise TimeoutError
    assert check(obs(), ACCEPTED, today=TODAY, fetch=boom)[0] == "flagged"


def test_validate_reviews_in_date_order_so_later_values_compare_with_earlier(tmp_path):
    store = FileStore(tmp_path / "s.jsonl")
    for o in ACCEPTED + [obs(160.1), obs(158.0, as_of="2026-11-20", quote="158円")]:
        store.put(o)
    counts = validate(store, today=TODAY, fetch=page_with("北海道 灯油 店頭 160.1円 158円"))
    assert counts == {"accepted": 2, "rejected": 0, "flagged": 0}
    assert latest(store.all(), KERO).value == 160.1


def test_drift_compares_the_model_with_the_latest_accepted():
    rows = {r["parameter"]: r for r in drift([obs(160.1, status="accepted")])}
    assert rows[KERO]["model"] == 156.8 and rows[KERO]["change"] == pytest.approx(160.1 / 156.8 - 1)


# ------------------------------------------------------------------------------------------ linkup
class FakeResponse:
    def __init__(self, payload, code=200):
        self.payload, self.status_code, self.text = payload, code, json.dumps(payload)

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload, code=200):
        self.payload, self.code, self.calls = payload, code, []

    def post(self, url, json, headers, timeout):
        self.calls.append((url, json, headers))
        return FakeResponse(self.payload, self.code)


ANSWER = {"data": {"found": True, "value": 160.1, "unit": "円/L", "as_of": "2026-11-23",
                   "source_url": PAGE, "quote": "北海道 160.1円"},
          "sources": [{"type": "text", "name": "ANRE", "url": PAGE, "content": "...", "favicon": ""}]}


def test_linkup_request_is_structured_with_sources():
    s = FakeSession(ANSWER)
    L.search("q", api_key="k", session=s)
    url, body, headers = s.calls[0]
    assert url == L.URL and headers["Authorization"] == "Bearer k"
    assert body["outputType"] == "structured" and body["includeSources"] is True
    assert json.loads(body["structuredOutputSchema"])["type"] == "object"   # a JSON string, root object


def test_ingest_stores_proposals_once(tmp_path):
    store = FileStore(tmp_path / "s.jsonl")
    s = FakeSession(ANSWER)
    added = L.ingest(store, [KERO], api_key="k", session=s, log=lambda *_: None)
    assert len(added) == 1 and added[0].status == "proposed" and added[0].agent == L.AGENT
    assert L.ingest(store, [KERO], api_key="k", session=s, log=lambda *_: None) == []   # same claim again
    assert len(store.all()) == 1


def test_ingest_skips_not_found_and_errors(tmp_path):
    store = FileStore(tmp_path / "s.jsonl")
    assert L.ingest(store, [KERO], api_key="k", session=FakeSession({"data": {"found": False}}),
                    log=lambda *_: None) == []
    assert L.ingest(store, [KERO], api_key="k", session=FakeSession({"error": "x"}, 429), log=lambda *_: None) == []


def test_missing_source_url_falls_back_to_the_first_source():
    a = {"data": {**ANSWER["data"], "source_url": ""}, "sources": ANSWER["sources"]}
    assert L.to_observation(PARAMETERS[KERO], a, "now").source_url == PAGE


# -------------------------------------------------------------------------------------------- stores
def test_file_store_never_overwrites_a_review_with_a_new_proposal(tmp_path):
    store = FileStore(tmp_path / "s.jsonl")
    o = obs()
    store.put(o)
    store.set_status(o, "accepted", "ok", "validator")
    assert store.put(o) is False
    assert FileStore(tmp_path / "s.jsonl").all()[0].status == "accepted"   # persisted


class FakeDriver:
    def __init__(self):
        self.queries = []

    def execute_query(self, query, params, database_=None):
        self.queries.append((query, params))
        return ([{"is_new": True}] if "RETURN is_new" in query else []), None, None

    def close(self):
        pass


def test_neo4j_store_merges_the_observation_graph():
    d = FakeDriver()
    store = Neo4jStore("bolt://x", "u", "p", driver=d)
    assert all("IF NOT EXISTS" in q for q, _ in d.queries)        # constraints first, idempotent
    o = obs()
    assert store.put(o) is True
    q, p = d.queries[-1]
    for rel in ("MEASURES", "CITES", "PROPOSED", "PART_OF", "ABOUT"):
        assert rel in q
    assert p["id"] == o.id and p["subject"] == "region:hokkaido" and p["source_url"] == PAGE
    store.set_status(o, "flagged", "why", "validator")
    assert "REVIEWED" in d.queries[-1][0] and d.queries[-1][1]["status"] == "flagged"


# ------------------------------------------------------------------------------------- committed feed
def test_committed_feed_is_accepted_sourced_and_matches_the_model():
    rows = read_csv(FEED_CSV)
    assert rows, "the feed starts with the model's own values"
    for o in rows:
        assert o.status == "accepted" and o.source_url.startswith("https://") and o.reason, o.id
        assert o.parameter in PARAMETERS and normalise_unit(o.unit, PARAMETERS[o.parameter]), o.id
    for r in drift(rows):
        if r["latest"] is not None:
            assert r["change"] == pytest.approx(0.0), f"{r['parameter']}: model and feed disagree; update both"


def test_the_question_pins_the_unit_and_moves_qualifiers_to_the_quote():
    q = L.ask(PARAMETERS[KERO])
    assert '"yen/L"' in q and "quote" in q and "found to false" in q
