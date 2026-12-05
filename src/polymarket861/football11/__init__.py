"""CLI for the eleven-league, read-only football study."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path


from .. import market_provider as public
from ..store import instant, iso
from . import calendar, fixture_forecasts, markets, pilot, pilot_coverage, sports, storage
from .http import Reader, client as http_client
from .registry import FAMILIES, LEAGUES, League

check_root = storage.check_root
CONTROL = League("epl", "英超盘口对照", 0, public.SPORT_MARKETS["epl"][0], "")


def status(path, *, detail=False, leagues=None):
    from . import handicap_paper, official_rounds, pilot_handicaps

    report = {
        "schema": "football11-observations-v1",
        "checked_at": iso(datetime.now(UTC)),
        "mode": "research_only",
        "fixture_forecasts": [],
        "fixture_forecasts_lookahead": [],
        "fixture_forecast_coverage": {"leagues": {}},
        "leagues": [],
    }
    day_end = instant(report["checked_at"]) + timedelta(days=1)
    with storage.database(path) as db:
        if db is not None:
            db.execute("BEGIN")
        for code in dict.fromkeys(leagues or LEAGUES):
            league = LEAGUES[code]
            row = {
                "league": code,
                "name": league.name,
                "bsd_league_id": league.bsd,
                "gamma_series_id": league.series,
                "official_schedule": league.schedule_url,
                "official_denominator": None,
                "official_round_denominator": official_rounds.coverage(db, code, report["checked_at"]),
                "schedule": {"state": "not_collected"},
                "market_scan": {
                    "state": "not_scanned",
                    "families": dict.fromkeys(FAMILIES),
                },
                "lineups": {"observations": 0, "both_confirmed_fixtures": 0},
                "eligibility": "research_only",
                "scheduled_fixtures_24h": 0,
            }
            forecasts, overlaps = [], []
            if db is not None:
                # A consumer may open this snapshot up to 45 minutes after publication.
                forecasts, overlaps = fixture_forecasts.fixtures(db, code, report["checked_at"], horizon=timedelta(days=1, minutes=45))
                row["handicap_forward_paper"] = handicap_paper.fixture_state(db, code, forecasts, report["checked_at"])
                row["handicap_forward_quotes"] = pilot_handicaps.summary(db, code, report["checked_at"], detail=detail)
                report["fixture_forecasts_lookahead"].extend(r for r in forecasts if instant(r["kickoff"]) > day_end)
                forecasts = [r for r in forecasts if instant(r["kickoff"]) <= day_end]
                overlaps = [r for r in overlaps if instant(r["kickoff"]) <= day_end]
                row["scheduled_fixtures_24h"] = len(forecasts)
                report["fixture_forecasts"].extend(forecasts)
                row["official_denominator"] = calendar.coverage(
                    db, code, report["checked_at"]
                )
                latest = db.execute(
                    "SELECT finished,report FROM collections WHERE league=? AND finished<=? "
                    "ORDER BY finished DESC,id DESC LIMIT 1",
                    (code, report["checked_at"]),
                ).fetchone()
                if latest:
                    row["schedule"] = {
                        **json.loads(latest["report"]),
                        "checked_at": latest["finished"],
                    }
                scan = db.execute(
                    "SELECT finished,report FROM scans WHERE league=? AND finished<=? "
                    "ORDER BY finished DESC,id DESC LIMIT 1",
                    (code, report["checked_at"]),
                ).fetchone()
                if scan:
                    data = json.loads(scan["report"])
                    if not detail:
                        data.pop("fixtures", None)
                        data.pop("book_probe", None)
                    row["market_scan"] = {**data, "checked_at": scan["finished"]}
                row["lineups"] = sports.lineup_coverage(db, code, at=report["checked_at"], detail=detail)
                row["market_pilot"] = pilot_coverage.summary(db, code, report["checked_at"], detail=detail)
            known = row["scheduled_fixtures_24h"]
            coverage = {"known_fixtures": known, "unmatched_venue_overlaps": overlaps,
                        "with_probability": sum(bool(r["probabilities"]) for r in report["fixture_forecasts"] if r["league"] == code),
                        "schedule_sources": {
                            "bsd": {"state": row["schedule"]["state"], "checked_at": row["schedule"].get("checked_at")},
                            "gamma": {"state": row["market_scan"]["state"], "checked_at": row["market_scan"].get("checked_at")},
                            "official": {"registered": bool(row.get("official_denominator"))}}}
            sources = coverage["schedule_sources"]
            for source in ("bsd", "gamma"):
                when = sources[source]["checked_at"]
                # BSD runs hourly; the existing venue catalogue expires after one hour.
                fresh = bool(when and timedelta(0) <= instant(report["checked_at"]) - instant(when) <= timedelta(hours=1))
                sources[source]["fresh"] = fresh
                if not fresh and sources[source]["state"] == "ok":
                    sources[source]["state"] = "stale"
            coverage["status"] = ("observed" if sources["bsd"]["state"] == "ok" and sources["gamma"]["state"] == "ok" else
                                  "partial" if known or any(sources[s]["state"] == "ok" for s in ("bsd", "gamma")) else "unavailable")
            report["fixture_forecast_coverage"]["leagues"][code] = coverage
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
                    "attempts": pilot.run(args.data_dir, profiles, client, clock=lambda: datetime.now(UTC),
                                          prepared=getattr(args, "prepared_forecasts", None),
                                          on_fill=getattr(args, "publish_handicap_fills", None))}

        def run_one(profile):
            with storage.database(args.data_dir, write=True) as db:
                reader = Reader(db, client, key)
                if args.action == "lineups":
                    return {
                        "league": profile.code,
                        "observations": sports.poll_lineups(reader, profile, now),
                    }
                if args.action == "collect":
                    from . import handicap_settlements

                    result = sports.schedule(reader, profile, now, end)
                    storage.store_rows(db, f"{profile.code}:schedule collection report",
                                       "INSERT INTO collections(league,finished,report) VALUES(?,?,?)",
                                       [(profile.code, iso(reader.clock()), json.dumps(result))])
                    handicap_settlements.observe(reader, profile.code)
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
        news = {}
        if args.action == "lineups":
            from . import news_discovery

            with storage.database(args.data_dir, write=True) as db:
                news["team_news_discovery"] = news_discovery.collect(db, client, [profile.code for profile in profiles])
    return {
        "schema": "football11-observations-v1",
        "started_at": iso(now),
        "finished_at": iso(datetime.now(UTC)),
        "mode": "research_only",
        **news,
        "leagues": [r for r in reports if r["league"] != CONTROL.code],
        **({"market_control": reports[-1]} if profiles[-1] == CONTROL else {}),
    }


def _backtest(args):
    from .history import backtest

    return backtest(args)


def _form_replay(args):
    from .history import backtest

    return backtest(args, team_form=True)


def _handicap_replay(args):
    from .history import backtest

    return backtest(args, handicap=True)


def _lineup_replay(args):
    from .lineup_replay import command

    return command(args)


def _lineup_score(args):
    from .lineup_scores import command

    return command(args)


def _k1_handicap_replay(args):
    from .k1_handicap import command

    return command(args)


def _historical_personnel(args):
    from .historical_personnel import command

    return command(args)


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
    fields = actions.add_parser("history-fields", help="用已收原件复核荷甲两季固定抽样的四项球员与 xG 覆盖")
    fields.add_argument("--official", type=Path, required=True, help="两季官方抽样的固定比赛与比分附件")
    fields.add_argument("--calendar-proof", type=Path, help="官方阶段抽样回执，默认与比赛附件同目录的 official-calendar-proof.json")
    fields.add_argument("--as-of", help="仅读取截至此 UTC 时刻的来源回执")
    fields.add_argument("--detail", action="store_true", help="列出每场匹配、覆盖状态和回执摘要")
    fields.set_defaults(func=_historical_personnel)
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
    form = actions.add_parser("form-replay", help="从固定公共历史同场回放十一联赛的 M0/M1/M2")
    handicap = actions.add_parser("handicap-replay", help="用固定公共历史回放四条全场让球线的赢盘概率与校准")
    for action in (form, handicap):
        action.add_argument("--league", dest="leagues", choices=LEAGUES, nargs="+", default=list(LEAGUES))
        action.add_argument("--archives", type=Path, help="显式选择本地固定 Git 原件，须配中心清单")
        action.add_argument("--center-manifest", type=Path, help="正式中心清单回应文件，或存放三套固定清单的目录")
    form.set_defaults(func=_form_replay)
    handicap.set_defaults(func=_handicap_replay)
    k1 = actions.add_parser("k1-handicap-replay", help="从登记的韩国 K1 中心公开成员回放四条让球线")
    k1.add_argument("--exchange", type=Path, help="指定已验证普通读回目录，省略时走中心公开读口")
    k1.set_defaults(func=_k1_handicap_replay)
    from . import mls_player_history

    asa = actions.add_parser("mls-player-history", help="按 ASA 比赛原件核对球员分钟和同位置替补的进攻数据")
    asa.add_argument("--start-date", required=True)
    asa.add_argument("--end-date", required=True)
    asa_source = asa.add_mutually_exclusive_group(required=True)
    asa_source.add_argument("--collect", action="store_true", help="读取 ASA 许可、赛事及球员原件，满页时按日期拆分")
    asa_source.add_argument("--receipts", nargs="+", type=int, metavar="ID", help="按原采集顺序用全部收件编号离线复算")
    asa.add_argument("--as-of", help="本地可用的最晚时刻")
    asa.add_argument("--replacement", nargs=6, metavar=("SEASON", "STAGE", "TEAM", "ROLE", "OUT", "IN"))
    asa.add_argument("--minutes", type=int, help="两位球员等量转移的情景分钟")
    asa.set_defaults(func=mls_player_history.command)
    sheets = actions.add_parser("lineup-replay", help="从已有回执回放双方正式首发的首次重算")
    scores = actions.add_parser("lineup-score", help="按固定公共赛果和已存完赛回执给原首发概率打分")
    for action in (sheets, scores):
        action.add_argument("--league", dest="leagues", choices=LEAGUES, nargs="+", default=list(LEAGUES))
        action.add_argument("--kickoff-from", required=True, help="UTC 或带时区的开球区间起点")
        action.add_argument("--kickoff-until", required=True, help="开球区间终点（不含）")
        action.add_argument("--as-of", required=True, help="预测回放能看到的最晚收件时间")
    sheets.add_argument("--player-inputs", action="store_true", help="从同份已核正式名单另列首发、替补位置和双队覆盖")
    sheets.set_defaults(func=_lineup_replay)
    scores.add_argument("--labels-as-of", required=True, help="赛后标签能看到的最晚收件时间")
    scores.add_argument("--score-readback", type=Path, help="日本 J1 以外联赛的固定第 65 批普通读回回执")
    scores.add_argument("--score-bodies", type=Path, help="第 65 批公开增量的按 SHA 定址原件目录")
    scores.add_argument("--j1-score-readback", type=Path, help="日本 J1 的固定第 63 批普通读回回执")
    scores.add_argument("--j1-score-bodies", type=Path, help="第 63 批公开增量的按 SHA 定址原件目录")
    scores.set_defaults(func=_lineup_score)
    from . import regulation_fits

    fit = actions.add_parser("fit-results", help="从核准的定日常规比分发布本联赛研究拟合")
    fit.add_argument("--file", required=True, type=Path)
    fit.set_defaults(func=regulation_fits.command)
    from . import news_discovery, official_rounds, team_reviews

    reviews = actions.add_parser("team-review-import", help="按比赛和来源许可登记伤停、球员状态或球队新闻复核")
    reviews.add_argument("--file", type=Path, required=True)
    reviews.add_argument("--original", type=Path, required=True)
    reviews.set_defaults(func=team_reviews.command)
    leads = actions.add_parser("team-news-leads", help="按比赛读取现有球队新闻索引、实际收到时间和待核指纹")
    leads.add_argument("--league", choices=LEAGUES, required=True)
    leads.add_argument("--fixture", required=True)
    leads.set_defaults(func=news_discovery.command)
    rounds = actions.add_parser("official-round-import", help="从已核官历原件登记范围有限的完整比赛轮次")
    rounds.add_argument("--file", type=Path, required=True, help="已登记的完整轮次核验包")
    rounds.add_argument("--originals", type=Path, required=True, help="已存官方原件和收件记录所在目录")
    rounds.set_defaults(func=official_rounds.command)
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
