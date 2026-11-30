"""The working store for Observations: Neo4j when configured, otherwise a JSON-lines file.

Graph (Neo4j). Node keys match the lineage graph of dcopt.common.provenance (a Source is keyed by
its URL, a Dataset by its register id), so both graphs can live in one database:

    (:Agent)-[:PROPOSED]->(:Observation)-[:MEASURES]->(:Parameter)-[:ABOUT]->(:Subject)
    (:Observation)-[:CITES {quote}]->(:Source {url})
    (:Observation)-[:PART_OF]->(:Dataset {key: "agent-feeds"})
    (:Agent)-[:REVIEWED {status, reason, at}]->(:Observation)

Every Observation field is also kept on the Observation node, so reading back needs no joins.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from dcopt.feeds import ROOT
from dcopt.feeds.catalog import PARAMETERS
from dcopt.feeds.observation import Observation

DATASET_KEY = "agent-feeds"
FILE_STORE = ROOT / "data" / "cache" / "feeds" / "store.jsonl"


class Store(Protocol):
    def put(self, obs: Observation) -> bool: ...                                  # True if new
    def all(self) -> list[Observation]: ...
    def set_status(self, obs: Observation, status: str, reason: str, by: str) -> None: ...
    def close(self) -> None: ...


# ------------------------------------------------------------------------------------------ file
class FileStore:
    """One JSON object per line, keyed by Observation.id. For running without Neo4j, and for tests."""

    def __init__(self, path: Path = FILE_STORE):
        self.path = path
        self._rows: dict[str, Observation] = {}
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    o = Observation.from_row(json.loads(line))
                    self._rows[o.id] = o

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("".join(json.dumps(o.to_row(), ensure_ascii=False) + "\n"
                                     for o in self._rows.values()), encoding="utf-8")

    def put(self, obs: Observation) -> bool:
        if obs.id in self._rows:               # never overwrite a review with a fresh proposal
            return False
        self._rows[obs.id] = obs
        self._save()
        return True

    def all(self) -> list[Observation]:
        return list(self._rows.values())

    def set_status(self, obs: Observation, status: str, reason: str, by: str) -> None:
        self._rows[obs.id] = self._rows.get(obs.id, obs).with_status(status, reason, by)
        self._save()

    def close(self) -> None:
        pass


# ----------------------------------------------------------------------------------------- neo4j
CONSTRAINTS = [f"CREATE CONSTRAINT {label.lower()}_key IF NOT EXISTS FOR (n:{label}) REQUIRE n.key IS UNIQUE"
               for label in ("Observation", "Parameter", "Source", "Agent", "Subject", "Dataset")]

PUT = """
MERGE (o:Observation {key: $id})
ON CREATE SET o += $props, o.created = true
WITH o, o.created AS is_new
REMOVE o.created
MERGE (p:Parameter {key: $parameter}) SET p.unit = $unit
MERGE (sub:Subject {key: $subject})
MERGE (p)-[:ABOUT]->(sub)
MERGE (s:Source {key: $source_url}) SET s.url = $source_url
MERGE (a:Agent {key: $agent})
MERGE (d:Dataset {key: $dataset})
MERGE (o)-[:MEASURES]->(p)
MERGE (o)-[c:CITES]->(s) SET c.quote = $quote
MERGE (a)-[:PROPOSED]->(o)
MERGE (o)-[:PART_OF]->(d)
RETURN is_new
"""

SET_STATUS = """
MATCH (o:Observation {key: $id})
SET o.status = $status, o.reason = $reason, o.reviewed_by = $by
MERGE (v:Agent {key: $by})
MERGE (v)-[r:REVIEWED]->(o) SET r.status = $status, r.reason = $reason, r.at = $at
"""

ALL = "MATCH (o:Observation) RETURN properties(o) AS o"


class Neo4jStore:
    """Observations in Neo4j (AuraDB or local). Needs the optional `neo4j` package: uv sync --extra feeds."""

    def __init__(self, uri: str, user: str, password: str, database: str | None = None, driver=None):
        if driver is None:
            from neo4j import GraphDatabase
            kw = {}
            if uri.split("://")[0].endswith("+s"):
                # Python builds from uv may not see the system roots (Aura's chain ends at SSL.com's root),
                # so verify against certifi's bundle, which requests already depends on.
                import certifi
                from neo4j import TrustCustomCAs
                uri = uri.replace("+s://", "://", 1)
                kw = {"encrypted": True, "trusted_certificates": TrustCustomCAs(certifi.where())}
            driver = GraphDatabase.driver(uri, auth=(user, password), **kw)
            driver.verify_connectivity()
        self.driver = driver
        self.database = database
        for q in CONSTRAINTS:
            self._run(q)

    def _run(self, query: str, **params):
        records, _, _ = self.driver.execute_query(query, params, database_=self.database)
        return records

    def put(self, obs: Observation) -> bool:
        props = obs.to_row()
        props.pop("id")
        param = PARAMETERS.get(obs.parameter)
        rec = self._run(PUT, id=obs.id, props=props, parameter=obs.parameter, unit=obs.unit,
                        subject=param.subject if param else "unknown", source_url=obs.source_url,
                        agent=obs.agent, quote=obs.quote, dataset=DATASET_KEY)
        return bool(rec and rec[0]["is_new"])

    def all(self) -> list[Observation]:
        return [Observation.from_row(r["o"]) for r in self._run(ALL)]

    def set_status(self, obs: Observation, status: str, reason: str, by: str) -> None:
        self._run(SET_STATUS, id=obs.id, status=status, reason=reason, by=by,
                  at=datetime.now(UTC).isoformat(timespec="seconds"))

    def close(self) -> None:
        self.driver.close()


def open_store(prefer_file: bool = False) -> Store:
    """Neo4j if NEO4J_URI is set (and not prefer_file), else the file store."""
    uri = os.environ.get("NEO4J_URI")
    if uri and not prefer_file:
        return Neo4jStore(uri, os.environ.get("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"],
                          os.environ.get("NEO4J_DATABASE") or None)
    return FileStore()
