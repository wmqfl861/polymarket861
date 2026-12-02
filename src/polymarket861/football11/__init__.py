"""CLI for the eleven-league, read-only football study."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path


from .. import market_provider as public
from ..store import iso
from . import calendar, markets, pilot, pilot_coverage, sports, storage
from .http import Reader, client as http_client
from .registry import FAMILIES, LEAGUES, League

check_root = storage.check_root
CONTROL = League("epl", "英超盘口对照", 0, public.SPORT_MARKETS["epl"][0], "")


def status(path, *, detail=False, leagues=None):
    report = {
        "schema": "football11-observations-v1",
        "checked_at": iso(datetime.now(UTC)),
        "mode": "research_only",
        "leagues": [],
    }
    with storage.database(path) as db:
        for code in dict.fromkeys(leagues or LEAGUES):
            league = LEAGUES[code]
            row = {
                "league": code,
                "name": league.name,
                "bsd_league_id": league.bsd,
                "gamma_series_id": league.series,
                "official_schedule": league.schedule_url,
                "official_denominator": None,
                "schedule": {"state": "not_collected"},
                "market_scan": {
                    "state": "not_scanned",
                    "families": dict.fromkeys(FAMILIES),
                },
                "lineups": {"observations": 0, "both_confirmed_fixtures": 0},
                "eligibility": "research_only",
            }
            if db is not None:
                row["official_denominator"] = calendar.coverage(
                    db, code, report["checked_at"]
                )
                latest = db.execute(
                    "SELECT finished,report FROM collections WHERE league=? "
                    "ORDER BY finished DESC,id DESC LIMIT 1",
                    (code,),
                ).fetchone()
                if latest:
                    row["schedule"] = {
                        **json.loads(latest["report"]),
                        "checked_at": latest["finished"],
                    }
                scan = db.execute(
                    "SELECT finished,report FROM scans WHERE league=? "
                    "ORDER BY finished DESC,id DESC LIMIT 1",
                    (code,),
                ).fetchone()
                if scan:
                    data = json.loads(scan["report"])
                    if not detail:
                        data.pop("fixtures", None)
                        data.pop("book_probe", None)
                    row["market_scan"] = {**data, "checked_at": scan["finished"]}
                row["lineups"] = sports.lineup_coverage(db, code, at=report["checked_at"], detail=detail)
                row["market_pilot"] = pilot_coverage.summary(db, code, report["checked_at"], detail=detail)
            report["leagues"].append(row)
        if db is not None:
            control = db.execute(
                "SELECT finished,report FROM scans WHERE league=? ORDER BY finished DESC,id DESC "
                "LIMIT 1",
                (CONTROL.code,),
            ).fetchone()
            if control:
                data = json.loads(control["report"])
                report["market_control"] = {
                    "league": CONTROL.code,
                    "checked_at": control["finished"],
                    "state": data["state"],
                    "book_states": data["book_states"],
                }
    return report


def run(args):
    if args.action == "status":
        return status(args.data_dir, detail=args.detail, leagues=args.leagues)
    now = datetime.now(UTC)
    end = now + timedelta(days=getattr(args, "days", 7))
    profiles = [LEAGUES[code] for code in dict.fromkeys(args.leagues or LEAGUES)]
    if args.action == "scan" and not args.no_control:
        profiles.append(CONTROL)
    key = os.environ.get("BZZOIRO_API_TOKEN")
    with storage.database(args.data_dir, write=True):
        pass
    with http_client() as client:
        if args.action == "pilot-markets":
            return {"mode": "research_only", "started_at": iso(now),
                    "attempts": pilot.run(args.data_dir, profiles, client, clock=lambda: datetime.now(UTC))}

        def run_one(profile):
            with storage.database(args.data_dir, write=True) as db:
                reader = Reader(db, client, key)
                if args.action == "lineups":
                    return {
                        "league": profile.code,
                        "observations": sports.poll_lineups(reader, profile, now),
                    }
                if args.action == "collect":
                    result = sports.schedule(reader, profile, now, end)
                    with db:
                        db.execute(
                            "INSERT INTO collections(league,finished,report) VALUES(?,?,?)",
                            (profile.code, iso(reader.clock()), json.dumps(result)),
                        )
                elif args.action == "scan":
                    result = markets.scan(
                        reader, profile, now, end, probe_books=profile == CONTROL and not args.catalog_only
                    )
                    with db:
                        db.execute(
                            "INSERT INTO scans(league,started,finished,window_end,report) VALUES(?,?,?,?,?)",
                            (
                                profile.code,
                                iso(now),
                                iso(reader.clock()),
                                iso(end),
                                json.dumps(result),
                            ),
                        )
                    result.pop("fixtures")
                    result.pop("book_probe")
                else:
                    raise ValueError("unknown football11 collection action")
                return {"league": profile.code, **result}

        with ThreadPoolExecutor(max_workers=min(4, len(profiles))) as pool:
            reports = list(pool.map(run_one, profiles))
    return {
        "schema": "football11-observations-v1",
        "started_at": iso(now),
        "finished_at": iso(datetime.now(UTC)),
        "mode": "research_only",
        "leagues": [r for r in reports if r["league"] != CONTROL.code],
        **({"market_control": reports[-1]} if profiles[-1] == CONTROL else {}),
    }


def _backtest(args):
    from .history import backtest

    return backtest(args)


def register(commands):
    parser = commands.add_parser("football11", help="十一联赛赛程、首发与只读盘口观测")
    actions = parser.add_subparsers(dest="action", required=True)
    sample = actions.add_parser(
        "history-sample", help="从官方阶段赛历分层抽取最多 100 场"
    )
    sample.add_argument("--league", choices=LEAGUES, required=True)
    sample.add_argument("--season", required=True)
    sample.add_argument("--stage", nargs="+", required=True)
    sample.set_defaults(func=calendar.sample_command)
    replay = actions.add_parser("backtest", help="用固定版本的公开档案回放 M0/M1")
    sources = replay.add_mutually_exclusive_group()
    sources.add_argument(
        "--archives",
        type=Path,
        help="显式读取本地固定版本 Git 档案目录",
    )
    sources.add_argument("--shared-public", action="store_true", help="从固定公共中心版本读取（默认）")
    replay.add_argument("--league", dest="leagues", choices=LEAGUES, nargs="+")
    replay.set_defaults(func=_backtest)
    for name, title in (
        ("calendar-import", "导入官方完整阶段赛程"),
        ("rights-import", "登记逐队来源许可"),
    ):
        sub = actions.add_parser(name, help=title)
        sub.add_argument("--file", type=Path, required=True)
        sub.set_defaults(func=calendar.import_file)
    score = actions.add_parser("score-audit", help="只读审计历史比分来源")
    score.add_argument("--league", choices=LEAGUES, dest="leagues", nargs="+")
    score.set_defaults(func=lambda args: sports.score_audit(args.data_dir, args.leagues))
    for action, help_text in (
        ("collect", "采集 BSD 赛程及赛果候选"),
        ("lineups", "采集本分钟到期的正式首发观察"),
        ("scan", "扫描 Gamma 目录并保留同机市场对照"),
        ("pilot-markets", "采集本时段逐场先导盘口及收盘凭证"),
        ("status", "从独立数据库读最近结果"),
    ):
        sub = actions.add_parser(action, help=help_text)
        sub.add_argument(
            "--league", dest="leagues", choices=LEAGUES, nargs="+", metavar="CODE"
        )
        if action in ("collect", "scan"):
            sub.add_argument("--days", type=int, choices=range(1, 15), default=7)
        if action == "scan":
            sub.add_argument(
                "--catalog-only", action="store_true", help="仅采集挂牌，跳过订单簿"
            )
            sub.add_argument(
                "--no-control", action="store_true", help="跳过同机五大联赛行情对照"
            )
        if action == "status":
            sub.add_argument(
                "--detail", action="store_true", help="附每场合约及所采订单簿的收件编号"
            )
        sub.set_defaults(func=run)
