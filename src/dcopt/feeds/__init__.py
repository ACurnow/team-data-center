"""Data agents: find new values for the model's inputs, check them, and hand the accepted ones to git.

    ingest    (linkup.py)    asks Linkup one question per parameter in catalog.py and stores each
                             answer as a *proposed* Observation, with its source URL and quote
    validate  (validate.py)  checks every proposed Observation (unit, bounds, date, the quote really
                             appears on the cited page, no implausible jump) and marks it
                             accepted, rejected or flagged (flagged = a person decides)
    export                   writes every accepted Observation to data/feeds/observations.csv; that
                             file is committed and pinned, so the model and CI never need the store
    drift                    compares the latest accepted value of each parameter with the value the
                             model uses today

The working store is Neo4j when NEO4J_URI is set (store.Neo4jStore: the Observation, its Source,
the Parameter it measures, the agent that proposed it and the review), otherwise a JSON-lines file in
data/cache/ (store.FileStore). Keys are read from the environment or from a git-ignored .env file.

Run    uv run python -m dcopt.feeds --help
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FEED_CSV = ROOT / "data" / "feeds" / "observations.csv"


def load_env(path: Path = ROOT / ".env") -> None:
    """Read KEY=VALUE lines from a git-ignored .env into os.environ, without overriding what is set."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
