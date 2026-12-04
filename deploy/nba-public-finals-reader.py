#!/usr/bin/python3 -I
"""One-shot public NBA reader. The deployment owns this script and its import directory."""

import json
import os
from pathlib import Path
import pwd
import sys


def main():
    if len(sys.argv) != 1 or os.getuid() == 0:
        return 2
    selector = sys.stdin.buffer.read(32)
    if selector not in (b"list\n", b"manifest\n", b"read\n"):
        return 2
    who = pwd.getpwuid(os.getuid())
    home = Path(who.pw_dir)
    os.environ.clear()
    os.environ.update(HOME=str(home), USER=who.pw_name, PATH=str(home / ".local/bin") + ":/usr/bin:/bin", LC_ALL="C.UTF-8")
    os.chdir("/")
    sys.path.insert(0, "/usr/local/lib/pm861-nba-public-finals/current")
    from polymarket861 import shared_history_public as public
    from polymarket861.nba.public_nba_transport import fixed_request, fixed_response

    op = selector.decode("ascii").strip()
    try:
        doc, trace = public._request(public._machine(), fixed_request(op))
        packet = {"response": fixed_response(op, doc), "trace": trace}
    except (ValueError, KeyError, TypeError, OSError):
        return 1
    print(json.dumps(packet, allow_nan=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
