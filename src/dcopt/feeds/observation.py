"""One value for one parameter, as one source states it, and what the validator made of it."""
from __future__ import annotations

import csv
import hashlib
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

STATUSES = ("proposed", "accepted", "rejected", "flagged")


@dataclass(frozen=True)
class Observation:
    parameter: str
    value: float
    unit: str
    as_of: str                # YYYY-MM-DD: the date the value applies to (survey date, publication date)
    source_url: str
    quote: str                # the sentence on the source page that states the value
    retrieved_utc: str
    agent: str                # who proposed it: "linkup-news", "seed:model", ...
    status: str = "proposed"
    reason: str = ""          # why it was accepted, rejected or flagged
    reviewed_by: str = ""

    @property
    def id(self) -> str:
        """Stable across runs: the same claim from the same source is one Observation."""
        raw = f"{self.parameter}|{self.value:g}|{self.unit}|{self.as_of}|{self.source_url}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def with_status(self, status: str, reason: str, by: str) -> Observation:
        assert status in STATUSES, status
        return replace(self, status=status, reason=reason, reviewed_by=by)

    def to_row(self) -> dict:
        return {"id": self.id, **asdict(self)}

    @classmethod
    def from_row(cls, row: dict) -> Observation:
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in row.items() if k in names}
        kw["value"] = float(kw["value"])
        return cls(**kw)


COLUMNS = ["id"] + [f.name for f in fields(Observation)]


def read_csv(path: Path) -> list[Observation]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return [Observation.from_row(r) for r in csv.DictReader(f)]


def write_csv(path: Path, observations: list[Observation]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted((o.to_row() for o in observations), key=lambda r: (r["parameter"], r["as_of"], r["id"]))
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def latest(observations: list[Observation], parameter: str, status: str = "accepted") -> Observation | None:
    """The most recent Observation of a parameter with the given status (latest as-of, then retrieval)."""
    pool = [o for o in observations if o.parameter == parameter and o.status == status]
    return max(pool, key=lambda o: (o.as_of, o.retrieved_utc), default=None)
