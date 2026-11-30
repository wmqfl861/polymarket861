"""十一联赛第一阶段修订后的三处口径复核：90 分钟比分、首发到达摘要、每场请求数。

上一轮同名探针按主线 4d74094 写成；这一版按主线 b809841 的函数签名和输出字段改写，
比赛场景（20 场、各自的“真实到达时刻”）与上一轮逐字相同，方便对照。
全部调用仓库原函数（polymarket861.football11.sports / storage / http / lineup_timing），不改源码。
网络用 httpx.MockTransport 顶替，时钟用可拨动的假时钟。所有比赛、球队都是虚构的。

A. sports.fixture() 的 90 分钟比分
   A1 上一轮的 6 行（按供应商文档“home_score / away_score are regulation time only”构造），
      看代码现在给出的候选比分和状态。
   A2 仓库新写进去的两条独立见证（两场真实 MLS 比赛，供应商签名由仓库源码给出），
      看它们怎样生效、差一个字段是否仍然生效、见证时间之前是否生效。

B. sports.poll_lineups() + sports.lineup_coverage()
   20 场同一时刻开球的虚构比赛，逐分钟从 T−24h05m 拨到开球，每分钟调用一次真实的 poll_lineups。
   跑两遍：一遍请求不耗时（回执时刻 = 整分钟），一遍每次请求耗时 1.5 秒（同一分钟里 20 场顺序请求）。
   读 lineup_coverage 的 by_cutoff，和按全部 20 场直接算出的真实到齐场数对照。

C. 每场比赛实际发出的请求数，以及日预算。

用法: PYTHONPATH=<仓库>/src python probe_football11_score_and_lineup_timing.py <输出.json>
"""
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from polymarket861 import store
from polymarket861.football11 import lineup_timing, sports, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import LEAGUES

LEAGUE = LEAGUES["por"]
MLS = LEAGUES["mls"]
KICKOFF = datetime(2027, 1, 16, 20, 0, tzinfo=UTC)


def row(event, league=LEAGUE, **changes):
    return {
        "id": event, "league_id": league.bsd, "season_id": 13,
        "home_team_id": event * 10 + 1, "away_team_id": event * 10 + 2,
        "home_team": f"H{event}", "away_team": f"A{event}",
        "event_date": store.iso(KICKOFF), "stage": "regular-season", "round_number": 18,
        "is_neutral_ground": False, "status": "upcoming", **changes,
    }


def part_a():
    cases = [
        ("常规时间 2-1，无加时", dict(home_score=2, away_score=1, extra_time_score=None, penalty_shootout=None), [2, 1]),
        ("常规 1-1，加时 1-0", dict(home_score=1, away_score=1, extra_time_score={"home": 1, "away": 0}, penalty_shootout=None), [1, 1]),
        ("常规 0-0，加时 1-0", dict(home_score=0, away_score=0, extra_time_score={"home": 1, "away": 0}, penalty_shootout=None), [0, 0]),
        ("常规 2-2，加时 0-0，点球 3-5", dict(home_score=2, away_score=2, extra_time_score={"home": 0, "away": 0}, penalty_shootout={"home": 3, "away": 5}), [2, 2]),
        ("常规 2-2，不踢加时直接点球 3-5", dict(home_score=2, away_score=2, extra_time_score=None, penalty_shootout={"home": 3, "away": 5}), [2, 2]),
        ("上一轮仓库单元测试用的那一行：3-3，加时 1-1，点球 4-3", dict(home_score=3, away_score=3, extra_time_score={"home": 1, "away": 1}, penalty_shootout={"home": 4, "away": 3}), [3, 3]),
    ]
    a1 = []
    for name, fields, documented in cases:
        got = sports.fixture(row(1, status="finished", **fields), LEAGUE)
        a1.append({
            "case": name,
            "input": fields,
            "regulation_score_if_vendor_doc_holds": documented,
            "code_score90_candidate": got["score90_candidate"],
            "code_score90_state": got["score90_state"],
            "code_score90_verified": got["score90_verified"],
            "code_final_no_shootout": got["final_no_shootout"],
            "agrees_with_vendor_doc": got["score90_candidate"] == documented,
        })

    # A2：仓库源码里的两条见证。签名字段逐项取自 sports._SCORE_WITNESSES 的键。
    a2 = []
    for key, value in sports._SCORE_WITNESSES.items():
        league_id, event, season, home, away, kickoff, main, pens = key
        regulation, full, url, sha, known_at = value
        base = {
            "id": event, "league_id": league_id, "season_id": season,
            "home_team_id": home, "away_team_id": away, "home_team": "H", "away_team": "A",
            "event_date": kickoff, "stage": "playoffs", "round_number": None,
            "is_neutral_ground": False, "status": "finished",
            "home_score": main[0], "away_score": main[1], "extra_time_score": None,
            "penalty_shootout": {"home": pens[0], "away": pens[1]},
        }
        after = store.iso(store.instant(known_at) + timedelta(seconds=1))
        before = store.iso(store.instant(known_at) - timedelta(seconds=1))
        variants = {
            "原样（不带 as_of）": (base, None),
            "as_of 在见证时刻之后": (base, after),
            "as_of 在见证时刻之前": (base, before),
            "同一场但点球比分差 1": ({**base, "penalty_shootout": {"home": pens[0], "away": pens[1] + 1}}, None),
            "同一签名但带一个空的加时字段 {0,0}": ({**base, "extra_time_score": {"home": 0, "away": 0}}, None),
        }
        for label, (raw, as_of) in variants.items():
            got = sports.fixture(raw, MLS, as_of=as_of)
            a2.append({
                "event": event, "variant": label,
                "provider_main_score": list(main), "provider_shootout": raw["penalty_shootout"],
                "provider_extra_time": raw["extra_time_score"],
                "code_score90_candidate": got["score90_candidate"],
                "code_score90_state": got["score90_state"],
                "code_score90_verified": got["score90_verified"],
                "code_final_no_shootout": got["final_no_shootout"],
                "witness_regulation": list(regulation), "witness_after_extra_time": list(full),
                "witness_url": url, "witness_known_at": known_at,
            })
    return {"A1_six_rows_under_vendor_doc": a1, "A2_repository_witnesses": a2}


# 每场的真实到达时刻：距开球多少分钟时主、客队正式名单在 BSD 变成 confirmed。None 表示开球前始终没有。
# 与上一轮探针的场景逐字相同。
SCENARIOS = (
    [dict(kind="两队同在 T−58 到达", home=58, away=58)] * 6
    + [dict(kind="两队同在 T−42 到达", home=42, away=42)] * 4
    + [dict(kind="官方 T−90 已公布，BSD 到 T−75 才开始看", home=75, away=75, published=90)] * 3
    + [dict(kind="主队 T−60，客队 T−12（落在 T−15 与 T−10 两次轮询之间）", home=60, away=12)] * 2
    + [dict(kind="只有主队到达，客队开球前一直没有", home=50, away=None)] * 2
    + [dict(kind="开球前一直只有预测阵容", home=None, away=None)] * 2
    + [dict(kind="接口整段时间返回 HTTP 500", home=58, away=58, broken=True)]
)


def simulate(latency_seconds):
    clock = {"now": KICKOFF - timedelta(days=2), "tick": 0}
    requests = {}

    def now():
        # 每读一次时钟前进 latency/2 秒：一次请求读两次（发出、收到），所以每次请求耗时 latency 秒，
        # 同一分钟里的 20 场顺序排队。
        value = clock["now"] + timedelta(seconds=clock["tick"] * latency_seconds / 2)
        clock["tick"] += 1
        return value

    def lineups_reply(event, minutes_before):
        plan = SCENARIOS[event - 1]
        if plan.get("broken"):
            return httpx.Response(500)
        sides, confirmed_any = {}, False
        for side, team in (("home", event * 10 + 1), ("away", event * 10 + 2)):
            arrived = plan[side] is not None and minutes_before <= plan[side]
            confirmed_any |= arrived
            base = team * 100
            sides[side] = {"team_id": team, "players": [{"id": base + j} for j in range(11 if arrived else 0)]}
        status = "confirmed" if confirmed_any else "predicted"
        return httpx.Response(200, json={"event_id": event, "lineup_status": status, "beta": not confirmed_any,
                                         "lineups": sides})

    def handler(request):
        path = request.url.path
        if path.endswith("/lineups/"):
            event = int(path.rstrip("/").split("/")[-2])
            requests[event] = requests.get(event, 0) + 1
            # 用整分钟算“距开球多少分钟”，与请求在这一分钟里排第几个无关
            minutes = (KICKOFF - clock["now"]).total_seconds() / 60
            return lineups_reply(event, minutes)
        return httpx.Response(200, json={"count": len(SCENARIOS), "next": None,
                                         "results": [row(i + 1) for i in range(len(SCENARIOS))]})

    with tempfile.TemporaryDirectory() as tmp, storage.database(Path(tmp) / "study", write=True) as db, \
            httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = Reader(db, client, "probe_only", now)
        sports.schedule(reader, LEAGUE, clock["now"], KICKOFF + timedelta(days=1))
        clock["now"] = KICKOFF - timedelta(minutes=1445)
        while clock["now"] <= KICKOFF:
            clock["tick"] = 0
            sports.poll_lineups(reader, LEAGUE, clock["now"])
            clock["now"] += timedelta(minutes=1)
        at = store.iso(KICKOFF + timedelta(minutes=1))
        coverage = sports.lineup_coverage(db, LEAGUE.code, at=at)
        quota = db.execute("SELECT requests FROM quota WHERE day=?", (store.iso(KICKOFF)[:10],)).fetchone()[0]
        plan = db.execute("SELECT document FROM football11_lineup_day_plans WHERE day=?",
                          (store.iso(KICKOFF)[:10],)).fetchone()
        plan = json.loads(plan[0]) if plan else None
    fixtures = coverage.pop("fixtures")
    return coverage, fixtures, requests, quota, plan


def truth_at(cutoff):
    """按全部 20 场、由“真实到达时刻”直接算：到截点那一刻为止，BSD 上能看到什么。"""
    counts = dict.fromkeys(("both", "home_only", "away_only", "no_confirmed", "interface_failure"), 0)
    for s in SCENARIOS:
        if s.get("broken"):
            counts["interface_failure"] += 1
            continue
        home = s["home"] is not None and s["home"] >= cutoff
        away = s["away"] is not None and s["away"] >= cutoff
        counts["both" if home and away else "home_only" if home else "away_only" if away else "no_confirmed"] += 1
    return counts


def part_b_and_c():
    runs = {}
    for label, latency in (("请求不耗时", 0.0), ("每次请求 1.5 秒", 1.5)):
        coverage, fixtures, requests, quota, plan = simulate(latency)
        table = {}
        for cutoff in lineup_timing.CUTOFFS:
            got = coverage["by_cutoff"][str(cutoff)]
            table[f"T-{cutoff}"] = {
                "code": {k: got[k] for k in ("denominator", "both", "both_separately", "home_only", "away_only",
                                             "no_confirmed", "interface_failure", "no_receipt", "unbound", "unreached")},
                "code_both_fraction": got["both_fraction"],
                "truth_visible_on_bsd_at_that_minute": truth_at(cutoff),
            }
        runs[label] = {
            "latency_seconds_per_request": latency,
            "by_cutoff": table,
            "summary_fields": {k: coverage[k] for k in (
                "denominator_source", "conditional_quantiles", "first_home_minutes_before", "first_away_minutes_before",
                "first_both_same_sheet_minutes_before", "first_any_minutes_before", "fixture_kickoff_versions_polled",
                "slots_claimed", "observations", "both_confirmed_fixtures", "both_missing_or_censored",
                "fixture_outcomes", "fixtures_with_missed_slots", "first_poll_both_confirmed", "first_both_censoring",
                "first_home_censoring", "first_away_censoring", "official_arrivals", "receipt_states")},
            "per_fixture": [{
                "event": f["fixture"], "scenario": SCENARIOS[f["fixture"] - 1]["kind"],
                "arrival_state": f["arrival_state"], "cutoffs": f["cutoffs"],
                "first_both": f["first_both"], "planned_slots": f["planned_slots"],
                "slots_claimed": f["slots_claimed"], "receipts": f["receipts"],
                "interface_failure_count": f["interface_failure_count"],
                "official_pre_state": f["official_pre_state"], "official_pre_reason": f["official_pre_reason"],
            } for f in sorted(fixtures, key=lambda f: f["fixture"])],
        }
        per_match = sorted(set(requests.values()))
        runs[label]["requests"] = {
            "lineup_requests_per_match": per_match,
            "bsd_requests_counted_on_matchday": quota,
            "day_plan_lineup_budget": plan and plan["lineup_budget"],
            "day_plan_admitted": plan and len(plan["admitted"]),
            "day_plan_omitted": plan and len(plan["omitted"]),
        }
    slots_on_matchday = sum(1 for n in lineup_timing.POLLS if n < 1440)
    c = {
        "polls_per_fixture_in_code": len(lineup_timing.POLLS),
        "polls_on_the_matchday_itself": slots_on_matchday,
        "lineup_cap_in_code": lineup_timing.LINEUP_CAP,
        "fixtures_per_utc_day_that_fit_if_all_slots_same_day": lineup_timing.LINEUP_CAP // len(lineup_timing.POLLS),
        "fixtures_per_utc_day_that_fit_matchday_slots_only": lineup_timing.LINEUP_CAP // slots_on_matchday,
    }
    return runs, c


def main(out):
    b, c = part_b_and_c()
    result = {"A_regulation_score": part_a(), "B_lineup_arrival_summary": b, "C_requests_and_quota": c}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print("A1. 上一轮的 6 行")
    for r in result["A_regulation_score"]["A1_six_rows_under_vendor_doc"]:
        print(" ", r["case"], "| 文档口径", r["regulation_score_if_vendor_doc_holds"], "| 代码", r["code_score90_candidate"],
              "|", r["code_score90_state"], "| 一致" if r["agrees_with_vendor_doc"] else "| 不一致")
    print("A2. 仓库的两条见证")
    for r in result["A_regulation_score"]["A2_repository_witnesses"]:
        print(" ", r["event"], r["variant"], "| 供应商", r["provider_main_score"], "| 代码 90 分钟", r["code_score90_candidate"],
              "|", r["code_score90_state"], "| 加时后", r["code_final_no_shootout"])
    for label, run in b.items():
        print("B.", label)
        for cutoff, t in run["by_cutoff"].items():
            print(" ", cutoff, "代码", {k: v for k, v in t["code"].items() if v}, "| 真实", {k: v for k, v in t["truth_visible_on_bsd_at_that_minute"].items() if v})
        print("  ", json.dumps(run["summary_fields"], ensure_ascii=False))
        print("  ", json.dumps(run["requests"], ensure_ascii=False))
    print("C.", json.dumps(c, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1])
