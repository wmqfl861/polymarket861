"""十一联赛一期的两处口径：BSD 加时比分怎么折算成 90 分钟比分；首发到达时间的摘要怎么算。

全部调用主线 4d74094 的原函数（polymarket861.football11.sports / storage / http），不改源码。
网络用 httpx.MockTransport 顶替，时钟用可拨动的假时钟。所有比赛、球队都是虚构的，
只用来看函数在给定输入下输出什么。

A. sports.fixture() 的 90 分钟比分候选
   BSD 文档对比分字段的说明（网页阅读工具转述，两次读取一致）：
   “home_score / away_score are regulation time only.”
   “Goals scored in extra time arrive in extra_time_score and a shootout in penalty_shootout,
     both null until they apply”
   “so a match in extra time shows an unchanged 90-minute scoreline unless you add the two together.”
   下面每一行都按这个文档口径构造，对照两种读法：
     文档口径  → 90 分钟比分 = home_score / away_score 本身；
     代码口径  → home_score / away_score 已含加时进球，要减去 extra_time_score。

B. sports.poll_lineups() + sports.lineup_coverage() 的到达时间摘要
   20 场同一时刻开球的虚构比赛，各有一个“真实到达时刻”。逐分钟从 T−24h05m 拨到开球，
   每分钟调用一次真实的 poll_lineups（等同部署机每分钟一次的定时器），最后读 lineup_coverage。
   供应商文档称 “we start looking 75 minutes out”，所以模拟里 BSD 最早在 T−75 才可能显示 confirmed。

C. 每场比赛的轮询次数与日配额
   数 poll_lineups 实际为一场比赛发出的请求数，并按代码里的日上限 5,625 推算一天能容纳多少场。

用法: PYTHONPATH=<仓库>/src python probe_football11_score_and_lineup_timing.py <输出.json>
"""
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from polymarket861 import store
from polymarket861.football11 import sports, storage
from polymarket861.football11.http import Reader
from polymarket861.football11.registry import LEAGUES

LEAGUE = LEAGUES["por"]
KICKOFF = datetime(2027, 1, 16, 20, 0, tzinfo=UTC)


def row(event, **changes):
    return {
        "id": event, "league_id": LEAGUE.bsd, "season_id": 13,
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
        ("常规 2-2，不踢加时直接点球 3-5（MLS 首轮赛制，仓库 EVIDENCE.md 记有同型实例）", dict(home_score=2, away_score=2, extra_time_score=None, penalty_shootout={"home": 3, "away": 5}), [2, 2]),
        ("仓库单元测试用的那一行：3-3，加时 1-1，点球 4-3", dict(home_score=3, away_score=3, extra_time_score={"home": 1, "away": 1}, penalty_shootout={"home": 4, "away": 3}), [3, 3]),
    ]
    out = []
    for name, fields, documented in cases:
        got = sports.fixture(row(1, status="finished", **fields), LEAGUE)
        cumulative = None
        et = fields["extra_time_score"]
        if et is None and fields["penalty_shootout"] is None:
            cumulative = [fields["home_score"], fields["away_score"]]
        elif et is not None:
            h, a = fields["home_score"] - et["home"], fields["away_score"] - et["away"]
            cumulative = [h, a] if h >= 0 and a >= 0 else None
        out.append({
            "case": name,
            "input": fields,
            "regulation_score_if_vendor_doc_holds": documented,
            "code_score90_candidate": got["score90_candidate"],
            "code_final_no_shootout": got["final_no_shootout"],
            "agrees_with_vendor_doc": got["score90_candidate"] == documented,
            "what_code_assumes_instead": cumulative,
        })
    return out


# 每场的真实到达时刻：距开球多少分钟时主、客队正式名单在 BSD 变成 confirmed。None 表示开球前始终没有。
# “published” 是官方实际公布的提前量（BSD 看不到 T−75 之前）。
SCENARIOS = (
    [dict(kind="两队同在 T−58 到达", home=58, away=58)] * 6
    + [dict(kind="两队同在 T−42 到达", home=42, away=42)] * 4
    + [dict(kind="官方 T−90 已公布，BSD 到 T−75 才开始看", home=75, away=75, published=90)] * 3
    + [dict(kind="主队 T−60，客队 T−12（落在 T−15 与 T−10 两次轮询之间）", home=60, away=12)] * 2
    + [dict(kind="只有主队到达，客队开球前一直没有", home=50, away=None)] * 2
    + [dict(kind="开球前一直只有预测阵容", home=None, away=None)] * 2
    + [dict(kind="接口整段时间返回 HTTP 500", home=58, away=58, broken=True)]
)


def part_b_and_c():
    clock = {"now": KICKOFF - timedelta(days=2)}
    requests = {}

    def lineups_reply(event, minutes_before):
        plan = SCENARIOS[event - 1]
        if plan.get("broken"):
            return httpx.Response(500)
        sides = {}
        confirmed_any = False
        for side, team in (("home", event * 10 + 1), ("away", event * 10 + 2)):
            arrived = plan[side] is not None and minutes_before <= plan[side]
            confirmed_any |= arrived
            base = team * 100
            sides[side] = {"team_id": team, "players": [{"id": base + j} for j in range(11 if arrived else 0)]}
        if not confirmed_any:
            return httpx.Response(200, json={"event_id": event, "lineup_status": "predicted", "beta": True,
                                             "lineups": sides})
        return httpx.Response(200, json={"event_id": event, "lineup_status": "confirmed", "beta": False,
                                         "lineups": sides})

    def handler(request):
        path = request.url.path
        if path.endswith("/lineups/"):
            event = int(path.rstrip("/").split("/")[-2])
            requests[event] = requests.get(event, 0) + 1
            minutes = (KICKOFF - clock["now"]).total_seconds() / 60
            return lineups_reply(event, minutes)
        return httpx.Response(200, json={"count": len(SCENARIOS), "next": None,
                                         "results": [row(i + 1) for i in range(len(SCENARIOS))]})

    with tempfile.TemporaryDirectory() as tmp, storage.database(Path(tmp) / "study", write=True) as db, \
            httpx.Client(transport=httpx.MockTransport(handler)) as client:
        reader = Reader(db, client, "probe_only", lambda: clock["now"])
        sports.schedule(reader, LEAGUE, clock["now"], KICKOFF + timedelta(days=1))
        clock["now"] = KICKOFF - timedelta(minutes=1445)
        while clock["now"] <= KICKOFF:
            sports.poll_lineups(reader, LEAGUE, clock["now"])
            clock["now"] += timedelta(minutes=1)
        coverage = sports.lineup_coverage(db, LEAGUE.code)
        states = {}
        for event, state, n in db.execute("SELECT event,state,count(*) FROM lineups GROUP BY event,state"):
            states.setdefault(event, {})[state] = n
        quota = db.execute("SELECT requests FROM quota WHERE day=?", (store.iso(KICKOFF)[:10],)).fetchone()[0]

    # 按全部 20 场为分母，直接由“真实到达时刻”算各截点的两队到齐比例
    def both_by(cutoff):
        return sum(1 for s in SCENARIOS if not s.get("broken") and s["home"] is not None and s["away"] is not None
                   and min(s["home"], s["away"]) >= cutoff)

    truth = {f"两队到齐不晚于 T−{c}": f"{both_by(c)}/{len(SCENARIOS)}" for c in (75, 60, 45, 30, 15, 10)}
    per_match = sorted(set(requests.values()))
    return {
        "scenarios": [{"event": i + 1, **s, "requests": requests.get(i + 1, 0), "states": states.get(i + 1, {})}
                      for i, s in enumerate(SCENARIOS)],
        "lineup_coverage_output": coverage,
        "full_denominator_truth": truth,
        "notes": [
            "摘要的三个分位数只在观察到确认的场次里算；20 场里有 5 场不在其中。",
            "3 场官方在 T−90 已公布的比赛，摘要里是 75.0 分钟，没有“只知道不晚于此”的标志。",
            "both_missing_or_censored 把单边到达、始终未到、接口故障三种情况合成一个数。",
        ],
    }, {
        "lineup_requests_per_match": per_match,
        "plan_text": "DATA-AND-NEWS.md 预算按 T−75 到 T−15 每场 61 次；PILOT.md 另加 T−24h、T−3h 共 63 次",
        "bsd_requests_counted_on_matchday": quota,
        "daily_cap_in_code": 5625,
        "schedule_requests_per_day": 11 * 24,
        "matches_per_utc_day_that_fit": (5625 - 11 * 24) // per_match[-1],
        "plan_busy_day_matches": 60,
        "plan_busy_day_requests_with_code_polling": 11 * 24 + 60 * per_match[-1],
    }


def main(out):
    b, c = part_b_and_c()
    result = {"A_regulation_score": part_a(), "B_lineup_arrival_summary": b, "C_requests_and_quota": c}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print("A. 90 分钟比分")
    for r in result["A_regulation_score"]:
        print(" ", r["case"], "| 文档口径", r["regulation_score_if_vendor_doc_holds"], "| 代码", r["code_score90_candidate"],
              "| 一致" if r["agrees_with_vendor_doc"] else "| 不一致")
    print("B. 首发到达摘要")
    print(json.dumps(b["lineup_coverage_output"], ensure_ascii=False))
    print(json.dumps(b["full_denominator_truth"], ensure_ascii=False))
    print("C. 请求数与配额")
    print(json.dumps(c, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1])
