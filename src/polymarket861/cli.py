"""Local CLI. All market operations use public data or simulated balances."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import __version__


def _register_commands(commands, argv):
    # Market commands and the season heartbeat check can run without forecasting dependencies.
    arguments = iter(argv)
    for argument in arguments:
        if argument == "--data-dir":
            next(arguments, None)
        elif argument.startswith("--data-dir="):
            continue
        elif argument == "market":
            from . import market_archive

            market_archive.register(commands)
            return
        elif argument == "season" and next(arguments, None) == "watchdog":
            from . import season_alerts

            season_alerts.register_watchdog(season_alerts.season_actions(commands))
            return
        else:
            break

    from . import (
        big5_scheduler,
        dashboard,
        datasets,
        evidence,
        five_league_budget,
        football,
        football11,
        jobs,
        league_catalog,
        ledger,
        maintenance,
        market_archive,
        nba,
        news,
        news_market,
        operations,
        opportunity,
        pipeline,
        result_feed,
        runner,
        season,
        settlement,
        shadow,
        sports_odds,
        strategy,
    )

    for module in (
        nba,
        football11,
        datasets,
        league_catalog,
        big5_scheduler,
        news_market,
        maintenance,
        market_archive,
        five_league_budget,
        football,
        evidence,
        news,
        ledger,
        jobs,
        pipeline,
        runner,
        season,
        settlement,
        shadow,
        sports_odds,
        strategy,
        result_feed,
        dashboard,
        operations,
        opportunity,
    ):
        module.register(commands)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(
        prog="pm861", description="五大联赛和 NBA 赛前预测、评分与只读市场研究"
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="私有运行目录，保存 SQLite、档案及作业",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _register_commands(commands, argv)
    args = parser.parse_args(argv)
    try:
        from .nba import storage

        if args.command == "sports-odds":
            from . import sports_odds

            if args.data_dir is None:
                args.data_dir = Path(os.environ.get("PM861_SPORTS_ODDS_DATA_DIR", Path.home() / ".polymarket861-sports-odds"))
            if not (args.odds_action == "status" and args.snapshot):
                sports_odds.archive.check_root(args.data_dir)
        elif args.command == "football11":
            from . import football11

            if args.data_dir is None:
                args.data_dir = Path(os.environ.get("PM861_FOOTBALL11_DATA_DIR", Path.home() / ".polymarket861-football11"))
            football11.check_root(args.data_dir)
        elif args.command == "nba":
            if args.data_dir is None:
                args.data_dir = Path(os.environ.get("PM861_NBA_DATA_DIR", Path.home() / ".polymarket861-nba"))
            storage.check_nba_root(args.data_dir)
        else:
            if args.data_dir is None:
                args.data_dir = Path(os.environ.get("PM861_DATA_DIR", Path.home() / ".polymarket861"))
            storage.check_football_root(args.data_dir)
        result = args.func(args)
        if result is not None:
            print(
                json.dumps(
                    result, ensure_ascii=False, indent=2, allow_nan=False, default=str
                )
            )
        if hasattr(args, "result_exit_code"):
            return args.result_exit_code(result)
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        print(f"pm861: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    return 0
