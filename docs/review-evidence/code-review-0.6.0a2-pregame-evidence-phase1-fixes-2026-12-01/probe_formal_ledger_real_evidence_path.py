"""正式英超账本的资讯闸门：不替换 `_native_context`，让仓库自己的完整正式入场用例走真实取证路径。

仓库的四组账本测试（test_ledger、test_opportunity、test_strategy、test_archive_proof）在 setUp 里
调用 decision_evidence_fixture.use_scout，把 formal_decision_evidence._native_context 换成一份
十项全部 clear/confirmed 的合成报告。本探针做三件事：

A. 原样（带合成报告）跑仓库的“完整正式入场”用例，确认它能冻结并成交。
B. 只去掉合成报告这一处替换，其余一字不动，再跑同一个用例，看真实路径
   epl_formal_context -> football_pregame.epl_context 给出什么。
C. 测试用的赛程来源是合成的，没有生产环境里的“OpenLigaDB 加 Gamma 双源赛程确认”，所以 B 会先卡在
   赛程确认这一步。C 组只把 schedule_consensus.attest 换成一份合成的双源确认（生产环境的英超赛程
   自带这份确认），其余全部走真实代码，然后把两队的三项球队复核（伤停、球员状态、球队新闻）按
   tests/test_football_decision_evidence.py 的形状逐步人工登记进去，看要补到什么程度才放行。
D. 伤停一项在英超有自动放行的路：新闻采集对两队的轮询完整、没有任何待处理事项时，
   football_pregame._native_availability 直接给出 clear。D 组在 C4 的基础上不登记伤停复核，
   改由“新闻采集在某些时刻完成过一次完整轮询、没有任何伤停”来放行（只替换 football_pregame 里
   对 news.snapshot 的那一处调用，返回值只含覆盖信息，没有任何事实）。
   D1 只在冻结之前轮询过一次。D2 在冻结和成交之间又轮询了一次，内容一字未变，只是时间新了。
   D3 在 D1 的基础上，新闻快照里主队有一条有效的伤病事实（正式配方 B1 不读伤停，所以它不在“已计价事实”里）。
   D4 在 D3 的基础上再人工登记两队的伤停复核，看人工复核能不能解除。

用法：PYTHONPATH=<repo>/src:<repo>/tests python probe_formal_ledger_real_evidence_path.py OUT.json
全部数据是仓库测试自带的虚构比赛，不联网，只写临时目录。
"""

import json
import sys
from datetime import timedelta
from decimal import ROUND_FLOOR, Decimal
from types import SimpleNamespace
from unittest.mock import patch

import decision_evidence_fixture
import test_opportunity as match
from polymarket861 import evidence, football_pregame as fp, ledger, opportunity, pipeline, schedule_consensus, store


def quiet_news(polls, facts=()):
    """一份新闻快照：每队一个来源，在 polls 给出的时刻各完成过一次完整轮询；facts 为当时有效的球员事实（默认没有）。"""
    def snapshot(data_dir, fixture_id, cutoff):
        seen = [store.iso(match.CUT + p) for p in polls if match.CUT + p <= store.instant(cutoff)]
        if not seen:
            return {"coverage": {}, "facts": list(facts)}
        last = max(seen)
        source = {"id": "probe-wire", "status": "ok", "checked_at": last, "source_observed_at": last,
                  "provider_state_as_of": None, "availability_observed": True, "fetch_complete": True,
                  "issues": [], "pending_entries": 0, "revision_conflicts": 0, "invalid_entries": 0,
                  "unresolved_players": 0, "rejected_items": 0}
        side = {"sources": [source], "observed": True}
        return {"coverage": {"home": dict(side), "away": dict(side)}, "facts": list(facts)}
    return snapshot


def run(label, *, scout, reviews=(), schedule_proof=False, fitted=False, polls=None, facts=()):
    if polls is not None:
        # 只替换 football_pregame 模块里对 news 的引用，封存、账本等其余模块仍用真实的 news。
        with patch.object(fp, "news", SimpleNamespace(snapshot=quiet_news(polls, facts))):
            return {**run(label, scout=scout, reviews=reviews, schedule_proof=schedule_proof, fitted=fitted),
                    "news_polls_relative_to_cutoff_seconds": [p.total_seconds() for p in polls],
                    "active_player_facts_in_news_snapshot": list(facts)}
    if fitted:
        # 测试夹具只有 2 场训练比赛，预测回退到 B0 并带 fallback_reason，赛程与球队历史这一项因此不过。
        # 生产里正常拟合的 B1 没有这个标记。这里只在读回封存时去掉它，封存本身和摘要校验不动。
        real = pipeline._verified_seal
        with patch.object(pipeline, "_verified_seal", side_effect=lambda row: {**real(row), "fallback_reason": None}):
            return run(label, scout=scout, reviews=reviews, schedule_proof=schedule_proof)
    if schedule_proof:
        stamp = store.iso(match.CUT - timedelta(days=2))
        proof = {"openligadb": {"received_at": stamp}, "gamma": {"received_at": stamp}}
        with patch.object(schedule_consensus, "attest", return_value=proof):
            return run(label, scout=scout, reviews=reviews)
    original = decision_evidence_fixture.use_scout
    if not scout:
        decision_evidence_fixture.use_scout = lambda test: None
    try:
        case = match.Opportunities()
        case.setUp()
    finally:
        decision_evidence_fixture.use_scout = original
    try:
        sealed = case.seal()
        fair = Decimal(str(sealed["probabilities"]["total_over_2_5"]))
        price = (fair - Decimal("0.04")).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
        review_at = match.CUT - timedelta(minutes=6)
        registered = []
        if reviews:
            with match.at(review_at):
                evidence.register_source(case.root, {
                    "source_id": "probe-desk", "status": "active", "free": True, "upstream": "probe",
                    "terms_locator": "owned://probe",
                    "fields": {f: {"methods": ["manual"], "uses": ["prediction"]}
                               for f in ("form", "availability", "news")}})
            for side, team in (("home", match.HOME), ("away", match.AWAY)):
                for dimension in reviews:
                    body = (team + dimension).encode()
                    captured = store.archive_bytes(case.root, "probe-desk", body,
                                                   observed_at=review_at - timedelta(minutes=1))
                    stamp = store.iso(review_at)
                    with patch("polymarket861.evidence.now_utc", return_value=stamp):
                        evidence.import_evidence(case.root, [dict(
                            source_id="probe-desk", method="manual", field=fp.REVIEW_FIELDS[dimension],
                            fixture_id=match.FID, team=team, subject=team, claim_key=dimension,
                            published_at=stamp, received_at=stamp, locator="owned://probe/" + side, revision=1,
                            value={"competition": "epl", "season": match.CHAMP, "kickoff": store.iso(match.KICK),
                                   "original_sha256": captured["sha256"],
                                   "decision_review": {"topics": sorted(fp.REVIEW_TOPICS[dimension]),
                                                       "result": "no_material_change", "reviewed_links": []}})])
                    registered.append(f"{side}:{dimension}")
        case.book(match.CUT - timedelta(seconds=7), price)
        with match.at(match.CUT - timedelta(seconds=5)):
            placed = opportunity.process(case.root, match.SLUG)
        case.book(match.CUT + timedelta(seconds=6.4), price)
        with match.at(match.CUT + timedelta(seconds=8)):
            executed = opportunity.process(case.root, match.SLUG)
        report = ledger.ledger_report(case.root, "main")
        intent = report["intents"][0] if report["intents"] else {}
        gate = intent.get("decision_evidence") or {}
        later = intent.get("execution_decision_evidence") or {}
        checks = (gate.get("context") or {}).get("checks") or {}
        final = (later.get("context") or {}).get("checks") or {}
        return {
            "label": label,
            "synthetic_scout_report": scout,
            "manually_registered_team_reviews": registered,
            "states_after_freeze": [r["state"] for r in placed["decisions"]],
            "states_after_execution": [r["state"] for r in executed["decisions"]],
            "intent_status": intent.get("status"),
            "intent_reason": intent.get("reason"),
            "gate_eligible": gate.get("eligible"),
            "gate_reasons": gate.get("reasons"),
            "freeze_evidence_sha256": gate.get("evidence_sha256"),
            "execution_gate_eligible": later.get("eligible"),
            "execution_gate_reasons": later.get("reasons"),
            "execution_evidence_sha256": later.get("evidence_sha256"),
            "availability_at_freeze": {side: {k: row.get(k) for k in ("state", "source", "sha256", "observed_at")}
                                       for side, row in (checks.get("availability") or {}).items()},
            "availability_at_execution": {side: {k: row.get(k) for k in ("state", "source", "sha256", "observed_at")}
                                          for side, row in (final.get("availability") or {}).items()},
            "check_states": {dim: {side: (row.get("state"), row.get("reason")) for side, row in sides.items()}
                             for dim, sides in checks.items()},
            "cash": report["cash"], "initial_cash": report["initial_cash"],
        }
    finally:
        case.doCleanups()


INJURY = [{"id": "probe-fact-1", "team": match.HOME, "player_id": "p-9", "event": "injury", "status": "confirmed",
           "availability": "out", "chance_of_playing": 0, "position": "FW", "revision": 1, "conflict": False,
           "suspension_competition": None}]


def main(out):
    rows = [
        run("A 仓库测试原样：合成报告替换真实取证", scout=True),
        run("B 去掉合成报告，走真实 epl_formal_context", scout=False),
        run("C0 真实路径 + 合成的双源赛程确认，不登记任何球队复核", scout=False, schedule_proof=True),
        run("C1 同上 + 人工登记两队的球队新闻复核", scout=False, schedule_proof=True, reviews=("team_news",)),
        run("C2 同上 + 人工登记两队的球员状态与球队新闻复核", scout=False, schedule_proof=True,
            reviews=("player_form", "team_news")),
        run("C3 同上 + 人工登记两队全部三项复核（共六份）", scout=False, schedule_proof=True,
            reviews=("availability", "player_form", "team_news")),
        run("C4 同 C3，并按生产里正常拟合的预测处理（去掉夹具的回退标记）", scout=False, schedule_proof=True, fitted=True,
            reviews=("availability", "player_form", "team_news")),
        run("C5 同 C4，但六份复核一份都不登记", scout=False, schedule_proof=True, fitted=True),
        run("D1 伤停由新闻采集自动放行（冻结前 10 分钟轮询过一次），另登记四份复核", scout=False, schedule_proof=True,
            fitted=True, reviews=("player_form", "team_news"), polls=[timedelta(minutes=-10)]),
        run("D2 同 D1，但冻结与成交之间新闻采集又轮询了一次，内容没有任何变化", scout=False, schedule_proof=True,
            fitted=True, reviews=("player_form", "team_news"), polls=[timedelta(minutes=-10), timedelta(seconds=1)]),
        run("D3 同 D1，但新闻快照里主队有一条有效的伤病事实", scout=False, schedule_proof=True, fitted=True,
            reviews=("player_form", "team_news"), polls=[timedelta(minutes=-10)], facts=INJURY),
        run("D4 同 D3，再人工登记两队的伤停复核（六份复核齐全）", scout=False, schedule_proof=True, fitted=True,
            reviews=("availability", "player_form", "team_news"), polls=[timedelta(minutes=-10)], facts=INJURY),
    ]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2, default=str)
        f.write("\n")
    for r in rows:
        print(r["label"], "->", r["intent_status"], "|", r["states_after_execution"], "|",
              r["gate_reasons"] or r["execution_gate_reasons"] or r["intent_reason"])


if __name__ == "__main__":
    main(sys.argv[1])
