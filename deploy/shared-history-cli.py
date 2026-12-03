"""Dispatcher body installed with the project virtualenv's Python shebang."""

import os
import sys
from pathlib import Path


def main():
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--data-dir":
            i += 2
        elif args[i].startswith("--data-dir="):
            i += 1
        else:
            break
    if (args[i:i + 1] == ["public-results"] or args[i:i + 2] == ["football", "backtest"]
            or args[i:i + 3] == ["nba", "model", "backtest"]):
        src = Path(__file__).resolve().parents[1] / "current" / "src"
        if not (src / "polymarket861/shared_history_public.py").is_file():
            raise SystemExit("pm861: installed public backtest release is missing")
        sys.path.insert(0, str(src))
        from polymarket861.cli import main as backtest_cli

        return backtest_cli()
    production = str(Path(sys.executable).parent / "pm861")
    os.execv(production, [production, *args])


if __name__ == "__main__":
    raise SystemExit(main())
