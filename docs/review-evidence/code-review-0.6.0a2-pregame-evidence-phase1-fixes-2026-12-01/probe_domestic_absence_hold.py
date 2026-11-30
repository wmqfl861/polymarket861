"""西甲、德甲、意甲、法甲的赛前资讯闸门：两队六份人工复核齐全、双方确认首发早于预测截止时，
还有哪些情况会被拦下，人工复核能不能解除。

调用仓库原样的 football_pregame.domestic_context() 和 pregame_evidence.evaluate()。
来源登记、原件归档、复核导入都走仓库自己的 evidence.register_source / store.archive_bytes /
evidence.import_evidence（与 tests/test_football_decision_evidence.py 相同的做法）。
只替换一处：league_press.fixture_news_as_of（原本读俱乐部新闻链接的本机索引），按场景给出链接。
比赛、球队、球员全部虚构。

场景：
  E1 两队伤停名单都是空的，没有俱乐部新闻链接
  E2 主队伤停名单里有一名球员（其余同 E1）
  E3 客队有一条俱乐部新闻链接，球队新闻复核没有提到它
  E4 同 E3，但客队的球队新闻复核把这条链接列为已看过
  E5 两队都没有登记任何人工复核（其余同 E1）

用法: PYTHONPATH=<仓库>/src python probe_domestic_absence_hold.py <输出.json>
"""
import json
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from polymarket861 import evidence, football_pregame as fp, pregame_evidence, store

SOURCE = "probe-desk"
LINK = "https://example.org/club-story"


def scenario(label, *, absent=None, press=None, reviewed_links=(), reviews=True):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        start = store.instant(store.now_utc())
        at = start + timedelta(minutes=15)
        kickoff = store.iso(start + timedelta(hours=3))
        fixture = {"fixture_id": "lal/2026-27/home/away", "home": "Home CF", "away": "Away CF",
                   "season": "2026-27", "league": "lal", "kickoff": kickoff}
        info = {"digest": "a" * 64, "published": store.iso(start + timedelta(minutes=5)),
                "cutoff": store.iso(start + timedelta(minutes=4))}
        base = {"model": "B1", "evidence": {"input_sha256": "b" * 64, "training_matches": 222},
                "source_health": {"critical_stale": False, "overdue_team_results": {"home": [], "away": []}}}
        with patch("polymarket861.evidence_sources.now_utc", return_value=store.iso(start - timedelta(hours=1))):
            evidence.register_source(root, {
                "source_id": SOURCE, "status": "active", "free": True,
                "effective_at": store.iso(start - timedelta(hours=2)), "upstream": "probe",
                "terms_locator": "owned://probe",
                "fields": {f: {"methods": ["manual"], "uses": ["prediction"]}
                           for f in ("lineup", "form", "availability", "news")}})

        def ingest(side, field, value, claim, minute=-2):
            stamp = store.iso(start + timedelta(minutes=minute))
            team = fixture[side]
            with patch("polymarket861.evidence.now_utc", return_value=stamp):
                evidence.import_evidence(root, [dict(
                    source_id=SOURCE, method="manual", field=field, fixture_id=fixture["fixture_id"], team=team,
                    subject=team, claim_key=claim, published_at=stamp, received_at=stamp,
                    locator="owned://probe/" + side, revision=1,
                    value={"competition": "lal", "season": "2026-27", "kickoff": kickoff, **value})])

        for side in fp.SIDES:
            ingest(side, "lineup", {"confirmed": True, "starters": [side + str(i) for i in range(11)]}, "lineup")
            if not reviews:
                continue
            for dimension in fp.REVIEW_FIELDS:
                captured = store.archive_bytes(root, SOURCE, (fixture[side] + dimension).encode(),
                                               observed_at=start - timedelta(minutes=3))
                links = list(reviewed_links) if (dimension, side) == ("team_news", "away") else []
                ingest(side, fp.REVIEW_FIELDS[dimension], {
                    "original_sha256": captured["sha256"],
                    "decision_review": {"topics": sorted(fp.REVIEW_TOPICS[dimension]), "result": "no_material_change",
                                        "reviewed_links": links}}, dimension)
        injuries = {"state": "ok", "teams": {}}
        if absent:
            injuries["teams"][absent] = {"players": [{"player_id": 9, "name": "Probe Striker", "reason": "injury"}]}
        player = {"source": "api-football-v3", "lineup": {"teams": {}}, "injuries": injuries}
        news = {"teams": {press: {"items": [{"url": LINK, "received_at": store.iso(start - timedelta(minutes=30))}]}}
                if press else {}}
        with patch("polymarket861.league_press.fixture_news_as_of", return_value=news):
            ctx = fp.domestic_context(root, fixture, info, base, {}, {"last_verified": store.iso(start - timedelta(minutes=1))},
                                      player, at)
        verdicts = {stage: pregame_evidence.evaluate(
            ctx, sport="football", game_id=fixture["fixture_id"], kickoff=kickoff, home=fixture["home"],
            away=fixture["away"], seal=info["digest"], now=at, stage=stage) for stage in ("research", "paper")}
        return {
            "scenario": label,
            "manual_reviews_registered": 6 if reviews else 0,
            "team_with_listed_absence": absent, "team_with_club_news_link": press,
            "link_listed_as_reviewed": bool(reviewed_links),
            "check_states": {dim: {side: [row.get("state"), row.get("reason")] for side, row in sides.items()}
                             for dim, sides in ctx["checks"].items()},
            "research": {k: verdicts["research"][k] for k in ("eligible", "reasons")},
            "paper": {k: verdicts["paper"][k] for k in ("eligible", "reasons")},
        }


def main(out):
    rows = [
        scenario("E1 六份复核齐全，两队伤停名单为空，没有新闻链接"),
        scenario("E2 同 E1，主队伤停名单里有一名球员", absent="home"),
        scenario("E3 同 E1，客队有一条俱乐部新闻链接，复核没有提到它", press="away"),
        scenario("E4 同 E3，客队的球队新闻复核把这条链接列为已看过", press="away", reviewed_links=[LINK]),
        scenario("E5 同 E1，但没有登记任何人工复核", reviews=False),
    ]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
        f.write("\n")
    for r in rows:
        print(r["scenario"], "| 研究:", r["research"]["eligible"], r["research"]["reasons"],
              "| 模拟:", r["paper"]["eligible"], r["paper"]["reasons"])


if __name__ == "__main__":
    main(sys.argv[1])
