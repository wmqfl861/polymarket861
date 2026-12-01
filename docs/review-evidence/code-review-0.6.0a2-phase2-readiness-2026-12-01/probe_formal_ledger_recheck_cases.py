"""正式英超账本在“冻结”和“成交”之间重新取证时，什么算资料变了、什么不算（上一轮 S1-2 的复验和补充）。

沿用上一轮探针 1 的做法：不替换 formal_decision_evidence._native_context，让仓库自己的“完整正式入场”
用例（tests/test_opportunity.py）走真实的 epl_formal_context -> football_pregame.epl_context -> 账本。
为了走到闸门本身，补三处测试数据的缺口，与上一轮相同：
  1. 测试赛程没有“OpenLigaDB 加 Gamma 双源确认”，把 schedule_consensus.attest 换成一份合成的确认；
  2. 测试数据只有两场历史比赛，预测带回退标记，读回封存时去掉这个标记；
  3. 只替换 football_pregame 里对 news.snapshot 的那一处引用，给出“某些时刻完成过完整轮询”的覆盖信息。
其余全部是仓库的真实代码。两队的球员状态、球队新闻复核（四份）在冻结前 6 分钟人工登记。

每种情形都是：开球前 60 分钟前 5 秒冻结，之后 8 秒成交。区别只在这 13 秒之间发生了什么：
  G0 什么都没发生（对照）
  G1 新闻采集对两队各重查一次，内容一字未变（上一轮的 D2）
  G2 赛程被重新核验一次：两路原件的收件时刻和整页摘要都变了，比赛、球队、开球时刻没变
  G3 赛程重新核验后，Gamma 一侧绑定的赛事编号换了（比赛身份变了）
  G4 新闻快照里主队多出一条有效的伤病事实（冻结之后才出现）
  G5 主队多了一路可用的伤停来源（原来只有一路），事实仍然为空
  G6 主队唯一一路来源在这 13 秒里的那次重查失败了（状态不再是 ok），此前 10 分钟的那次是成功的

用法：PYTHONPATH=<repo>/src:<repo>/tests python probe_formal_ledger_recheck_cases.py OUT.json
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

BEFORE = timedelta(minutes=-10)   # 冻结之前的那次轮询
BETWEEN = timedelta(seconds=1)    # 冻结（截止前 5 秒）与成交（截止后 8 秒）之间


def source(name, at, status="ok"):
    stamp = store.iso(match.CUT + at)
    return {"id": name, "origin": name + ".example", "status": status, "checked_at": stamp,
            "source_observed_at": stamp, "provider_state_as_of": None, "availability_observed": status == "ok",
            "fetch_complete": status == "ok", "issues": [], "pending_entries": 0, "revision_conflicts": 0,
            "invalid_entries": 0, "unresolved_players": 0, "rejected_items": 0}


INJURY = {"id": "probe-fact-1", "team": match.HOME, "player_id": "p-9", "event": "injury", "status": "confirmed",
          "availability": "out", "chance_of_playing": 0, "position": "FW", "revision": 1, "conflict": False,
          "suspension_competition": None}


def news(scenario):
    def snapshot(data_dir, fixture_id, cutoff):
        late = store.instant(cutoff) >= match.CUT + BETWEEN
        home = [source("probe-wire", BEFORE)]
        away = [source("probe-wire", BEFORE)]
        facts = []
        if late and scenario == "G1":
            home, away = [source("probe-wire", BETWEEN)], [source("probe-wire", BETWEEN)]
        if late and scenario == "G4":
            home = [source("probe-wire", BETWEEN)]
            facts = [dict(INJURY)]
        if late and scenario == "G5":
            home = [source("probe-wire", BEFORE), source("probe-club", BETWEEN)]
        if late and scenario == "G6":
            home = [source("probe-wire", BETWEEN, status="error")]
        return {"coverage": {"home": {"sources": home, "observed": any(s["availability_observed"] for s in home)},
                             "away": {"sources": away, "observed": True}}, "facts": facts}
    return snapshot


def schedule(scenario):
    def attest(root, db, fixture, cutoff):
        late = store.instant(cutoff) >= match.CUT + BETWEEN and scenario in ("G2", "G3")
        stamp = store.iso(match.CUT + (BETWEEN if late else timedelta(days=-2)))
        teams = [match.HOME, match.AWAY]
        return {
            "fixture_id": fixture["fixture_id"], "kickoff": fixture["kickoff"], "season": fixture["season"],
            "confirmed_at": stamp,
            "openligadb": {"match_id": 902, "teams": teams, "kickoff": fixture["kickoff"], "received_at": stamp,
                           "sha256": ("b" if late else "a") * 64},
            "gamma": {"slug": match.SLUG, "event_id": "event-2" if late and scenario == "G3" else "event-1",
                      "teams": teams, "kickoff": fixture["kickoff"], "received_at": stamp,
                      "sha256": ("d" if late else "c") * 64},
        }
    return attest


def run(scenario, label):
    real = pipeline._verified_seal
    original = decision_evidence_fixture.use_scout
    decision_evidence_fixture.use_scout = lambda test: None
    try:
        case = match.Opportunities()
        case.setUp()
    finally:
        decision_evidence_fixture.use_scout = original
    try:
        with patch.object(fp, "news", SimpleNamespace(snapshot=news(scenario))), \
                patch.object(pipeline, "_verified_seal", side_effect=lambda row: {**real(row), "fallback_reason": None}), \
                patch.object(schedule_consensus, "attest", side_effect=schedule(scenario)):
            sealed = case.seal()
            fair = Decimal(str(sealed["probabilities"]["total_over_2_5"]))
            price = (fair - Decimal("0.04")).quantize(Decimal(".01"), rounding=ROUND_FLOOR)
            review_at = match.CUT - timedelta(minutes=6)
            with match.at(review_at):
                evidence.register_source(case.root, {
                    "source_id": "probe-desk", "status": "active", "free": True, "upstream": "probe",
                    "terms_locator": "owned://probe",
                    "fields": {f: {"methods": ["manual"], "uses": ["prediction"]} for f in ("form", "availability", "news")}})
            for side, team in (("home", match.HOME), ("away", match.AWAY)):
                for dimension in ("player_form", "team_news"):
                    captured = store.archive_bytes(case.root, "probe-desk", (team + dimension).encode(),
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
            case.book(match.CUT - timedelta(seconds=7), price)
            with match.at(match.CUT - timedelta(seconds=5)):
                opportunity.process(case.root, match.SLUG)
            frozen = ledger.ledger_report(case.root, "main")["intents"][0]
            case.book(match.CUT + timedelta(seconds=6.4), price)
            with match.at(match.CUT + timedelta(seconds=8)):
                opportunity.process(case.root, match.SLUG)
            report = ledger.ledger_report(case.root, "main")
        intent = report["intents"][0]
        first = intent.get("decision_evidence") or {}
        later = intent.get("execution_decision_evidence") or {}

        def pick(receipt, dimension):
            rows = ((receipt.get("context") or {}).get("checks") or {}).get(dimension) or {}
            return {side: {k: row.get(k) for k in ("state", "reason", "source", "sha256", "receipt_sha256", "observed_at")
                           if row.get(k) is not None} for side, row in rows.items()}

        return {
            "scenario": scenario, "label": label,
            "status_after_freeze": frozen["status"], "status_after_execution": intent["status"],
            "freeze_eligible": first.get("eligible"), "freeze_reasons": first.get("reasons"),
            "execution_eligible": later.get("eligible"), "execution_reasons": later.get("reasons"),
            "full_evidence_digest_same": first.get("evidence_sha256") == later.get("evidence_sha256"),
            "decision_digest_same": (first.get("decision_sha256") == later.get("decision_sha256")
                                     if first.get("decision_sha256") and later.get("decision_sha256") else None),
            "availability_at_freeze": pick(first, "availability"), "availability_at_execution": pick(later, "availability"),
            "schedule_at_freeze": pick(first, "schedule"), "schedule_at_execution": pick(later, "schedule"),
            "cash": report["cash"], "initial_cash": report["initial_cash"],
        }
    finally:
        case.doCleanups()


CASES = [
    ("G0", "什么都没发生（对照）"),
    ("G1", "新闻采集对两队各重查一次，内容一字未变"),
    ("G2", "赛程重新核验：两路原件的收件时刻和整页摘要变了，比赛身份没变"),
    ("G3", "赛程重新核验后 Gamma 绑定的赛事编号换了"),
    ("G4", "主队多出一条有效的伤病事实"),
    ("G5", "主队多了一路可用的伤停来源，事实仍为空"),
    ("G6", "主队唯一来源的那次重查失败"),
]


def main(out):
    rows = [run(*case) for case in CASES]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2, default=str)
        f.write("\n")
    for r in rows:
        print(r["scenario"], r["label"], "->", r["status_after_freeze"], "/", r["status_after_execution"],
              "| 完整摘要相同:", r["full_evidence_digest_same"], "| 决定摘要相同:", r["decision_digest_same"],
              "|", r["execution_reasons"])


if __name__ == "__main__":
    main(sys.argv[1])
