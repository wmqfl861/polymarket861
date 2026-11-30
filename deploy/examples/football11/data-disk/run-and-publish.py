#!/usr/bin/env python3
"""Run one native study action and publish its current summary in the same interpreter."""

import argparse
import fcntl
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from polymarket861 import football11


BASE = Path("/mnt/d/polymarket861-football11/state")
PUBLIC = Path("/var/lib/polymarket861-research/football11")


def publish():
    with (PUBLIC / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        report = football11.status(BASE)
        if report["schema"] != "football11-observations-v1" or report["mode"] != "research_only":
            raise ValueError("Unexpected football11 report")
        if {row["league"] for row in report["leagues"]} != set(football11.LEAGUES):
            raise ValueError("Incomplete football11 league summary")
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=PUBLIC,
                                         prefix=".status-", delete=False) as stream:
            path = Path(stream.name)
            try:
                json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False, default=str)
                stream.write("\n")
                stream.flush()
                os.fchmod(stream.fileno(), 0o640)
                os.fsync(stream.fileno())
                os.replace(path, PUBLIC / "observations.json")
            finally:
                path.unlink(missing_ok=True)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"collect", "lineups", "scan", "pilot-markets"}:
        raise SystemExit("Select collect, lineups, scan or pilot-markets")
    parser = argparse.ArgumentParser(prog="pm861")
    football11.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(["football11", sys.argv[1]])
    try:
        args.data_dir = football11.check_root(BASE)
        result = args.func(args)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False, default=str), flush=True)
        if args.action != "pilot-markets" or result.get("attempts"):
            publish()
    except (KeyError, OSError, ValueError, sqlite3.Error) as exc:
        print(f"pm861: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
