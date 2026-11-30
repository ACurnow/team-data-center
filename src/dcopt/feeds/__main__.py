"""Command line for the data agents. See dcopt.feeds for what each step does."""
from __future__ import annotations

import argparse
import sys

from dcopt.feeds import FEED_CSV, ROOT, load_env
from dcopt.feeds.catalog import PARAMETERS
from dcopt.feeds.observation import read_csv, write_csv


def cmd_seed(store, args) -> None:
    """Load the committed observations into the store, so a fresh store starts from git's history."""
    n = sum(store.put(o) for o in read_csv(FEED_CSV))
    print(f"seeded {n} new observations from {FEED_CSV.relative_to(ROOT)}")


def cmd_ingest(store, args) -> None:
    from dcopt.feeds.linkup import ingest
    print(f"ingest via Linkup ({args.depth}):")
    added = ingest(store, args.only or None, depth=args.depth)
    print(f"{len(added)} new proposed observations")


def cmd_validate(store, args) -> None:
    from dcopt.feeds.validate import http_fetch, validate
    print("validate:")
    counts = validate(store, fetch=None if args.no_fetch else http_fetch)
    print(", ".join(f"{v} {k}" for k, v in counts.items()))


def cmd_export(store, args) -> None:
    """Accepted observations (store + what git already has) to data/feeds/observations.csv."""
    merged = {o.id: o for o in read_csv(FEED_CSV)}
    merged.update({o.id: o for o in store.all() if o.status == "accepted"})
    write_csv(FEED_CSV, list(merged.values()))
    print(f"wrote {len(merged)} accepted observations to {FEED_CSV.relative_to(ROOT)}; "
          "re-pin with: uv run python -m dcopt.common.provenance --write")


def cmd_status(store, args) -> None:
    from dcopt.feeds.validate import drift
    obs = store.all()
    accepted = {o.id: o for o in read_csv(FEED_CSV)} | {o.id: o for o in obs if o.status == "accepted"}
    print("drift (model value vs latest accepted):")
    for r in drift(list(accepted.values())):
        latest = "—" if r["latest"] is None else f"{r['latest']:g} ({r['as_of']})"
        change = "" if r["change"] is None else f"  {r['change']:+.1%}"
        print(f"  {r['parameter']:44} model {r['model']:g} {r['unit']:8} latest {latest}{change}")
    waiting = [o for o in obs if o.status in ("flagged", "proposed")]
    print(f"\n{len(waiting)} waiting for a person or the validator:")
    for o in sorted(waiting, key=lambda o: o.parameter):
        print(f"  {o.status:8} {o.parameter} = {o.value:g} {o.unit} ({o.as_of}) {o.source_url}\n           {o.reason}")


def cmd_run(store, args) -> None:
    cmd_ingest(store, args)
    cmd_validate(store, args)
    cmd_export(store, args)
    cmd_status(store, args)


COMMANDS = {"seed": cmd_seed, "ingest": cmd_ingest, "validate": cmd_validate, "export": cmd_export,
            "status": cmd_status, "run": cmd_run}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m dcopt.feeds", description=__doc__)
    ap.add_argument("command", choices=list(COMMANDS),
                    help="seed | ingest | validate | export | status | run (= ingest, validate, export, status)")
    ap.add_argument("--only", nargs="*", choices=list(PARAMETERS), help="ingest only these parameters")
    ap.add_argument("--depth", default="standard", choices=["fast", "standard", "deep"], help="Linkup search depth")
    ap.add_argument("--no-fetch", action="store_true", help="validate without opening source pages (flags all)")
    ap.add_argument("--file-store", action="store_true", help="use the local file store even if NEO4J_URI is set")
    args = ap.parse_args(argv)
    load_env()
    from dcopt.feeds.store import open_store
    store = open_store(prefer_file=args.file_store)
    print(f"store: {type(store).__name__}")
    try:
        COMMANDS[args.command](store, args)
    except RuntimeError as e:          # LinkupError and other expected failures: a message, not a traceback
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
