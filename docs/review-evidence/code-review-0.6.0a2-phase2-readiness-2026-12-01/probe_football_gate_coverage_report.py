"""十四日闸门覆盖表（football_gate_coverage_14d）能不能报出上一轮 S1-1 的通过条件要的三组数：
进入价格筛选的场数、十项里每一项拦下的场数、通过的场数；同一场比赛在多次扫描里出现时是不是只算一次。

原样调用仓库的 polymarket861.football_gate_coverage.GateCoverage，喂 6 份虚构的扫描归档：
  场次 A：三次扫描都被“主队伤停”拦下，其中一次进入了价格筛选；
  场次 B：资讯通过，但没有进入价格筛选；
  场次 C：同一次扫描里价格和资讯都通过；
  场次 D：一次扫描里价格通过、资讯没过，另一次扫描里资讯通过、价格没过（不应算“同一次扫描双双通过”）；
  另有一份 15 天前的归档（应排除）、一份与前面时间戳重复的归档（应只算一次）、一份没有逐场行的旧归档（应单独计数）。

用法: PYTHONPATH=<仓库>/src python probe_football_gate_coverage_report.py <输出.json>
"""
import json
import sys
from datetime import UTC, datetime, timedelta

from polymarket861 import store
from polymarket861.football_gate_coverage import GateCoverage

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
KICK = NOW + timedelta(days=3)


def row(fixture, *, entered=None, price=None, eligible=None, reasons=()):
    out = {"league": "epl", "fixture_id": fixture, "kickoff": store.iso(KICK)}
    if entered is not None:
        out["price_screen_entered"] = entered
    if price is not None:
        out["price_strategy_passed"] = price
    if eligible is not None:
        out["decision_review"] = {"eligible": eligible, "reasons": list(reasons)}
    return out


def scan(minutes_ago, rows, *, feed_minutes_ago=None):
    at = NOW - timedelta(minutes=minutes_ago)
    out = {"checked_at": store.iso(at)}
    if rows is not None:
        out["football_feed_checked_at"] = store.iso(NOW - timedelta(minutes=feed_minutes_ago or minutes_ago + 1))
        out["football_gate_fixtures"] = rows
    return out


HOLD = ("availability.home.latest_availability_differs_from_priced_facts",)
scans = [
    scan(300, [row("A", entered=False, eligible=False, reasons=HOLD),
               row("B", entered=False, eligible=True),
               row("D", entered=True, price=True, eligible=False, reasons=("team_news.away.no_verified_team_review",))]),
    scan(200, [row("A", entered=True, price=True, eligible=False, reasons=HOLD),
               row("C", entered=True, price=True, eligible=True),
               row("D", entered=True, price=False, eligible=True)]),
    scan(100, [row("A", entered=False, eligible=False, reasons=HOLD)]),
    scan(90, [row("A", entered=True, price=True, eligible=True)], feed_minutes_ago=101),   # 与上一份同一批供数，应忽略
    scan(15 * 24 * 60, [row("Z", entered=True, price=True, eligible=True)]),                 # 15 天前，应排除
    scan(50, None),                                                                          # 旧归档，没有逐场行
]

coverage = GateCoverage(store.iso(NOW))
for item in scans:
    coverage.add(item)
report = coverage.report()
expected = {
    "distinct_feeds": 3, "archives_without_fixture_rows": 1, "distinct_fixtures": 4,
    "entered_price_screen": 3, "passed_price_strategy": 3, "gate_assessed": 4,
    "passed_evidence_gate": 3, "passed_price_and_evidence_same_scan": 1,
}
checks = {k: {"expected": v, "actual": report[k], "ok": report[k] == v} for k, v in expected.items()}
checks["blocked_at_least_once.availability.home"] = {
    "expected": 1, "actual": report["blocked_at_least_once"]["availability.home"],
    "ok": report["blocked_at_least_once"]["availability.home"] == 1}
checks["blocked_in_price_screen.team_news.away"] = {
    "expected": 1, "actual": report["blocked_in_price_screen"]["team_news.away"],
    "ok": report["blocked_in_price_screen"]["team_news.away"] == 1}
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump({"report": report, "checks": checks, "all_ok": all(c["ok"] for c in checks.values())}, f,
              ensure_ascii=False, indent=1)
    f.write("\n")
for name, c in checks.items():
    print(("通过" if c["ok"] else "不符"), name, "应为", c["expected"], "实际", c["actual"])
print("全部相符:", all(c["ok"] for c in checks.values()))
