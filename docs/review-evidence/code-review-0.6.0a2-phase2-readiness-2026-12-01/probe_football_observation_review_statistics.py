"""每日复盘里五大联赛“独立盘口观测”（football_model_market_observations）的汇总数，
能不能回答两个问题：模型看好的方向照做是赚是亏；被资讯闸门拦下的方向，照做是不是更差。

调用仓库原样的 scripts/replay_pregame_decisions.py：replay() 读归档、重算闸门结论、汇总；
report_group()、price_bands() 一行未改。replay() 里读部署机足球原件库取收盘价和兑付的那一步
（native_outcomes）换成直接返回模拟世界里的收盘中间价和赛果，其余全部是仓库代码。

三个模拟世界，各 400 场比赛、每场一个二元盘口（全场大小 2.5），两个方向都被观测到（与生产的
discover.model_market_observations 相同：一个盘口两个 token 各记一行）。固定随机种子：
  共同部分：真实概率 p 在 0.25 到 0.75 之间均匀取；首次中间价 = p + 噪声(标准差 0.03)，
            买卖价差 0.02；每份含费成本 = 卖一价 + 0.05 × 卖一价 × (1 − 卖一价)（体育盘口吃单费率的形状）；
            收盘中间价 = p + 噪声(0.01)；赛果按 p 抽；一半比赛资讯闸门通过、一半被拦。
  世界一：模型在所有比赛上都没有信息（模型概率 = 首次中间价 + 噪声 0.06）。闸门拦不拦与此无关。
  世界二：模型在所有比赛上都有信息（模型概率 = p + 噪声 0.02）。闸门拦不拦与此无关。
  世界三：闸门有用。通过的比赛上模型有信息，被拦的比赛上模型没有信息
          （相当于“被拦的比赛里有模型不知道、盘口知道的伤停”）。

输出：
  1. 复盘给出的 stages.football_observation 里，通过组和拦截组各自的 mean_hypothetical_net_per_share、
     mean_brier_first_observation，以及各价位段的每份假设损益；
  2. 同一批数据上，直接按“模型概率减含费成本是否不低于 3 个百分点”（五大联赛选单的最低优势）取方向，
     通过组和拦截组各自的每份盈亏、收盘中间价减首次卖一价，以及这两个数各自的标准差（看哪个读数噪声小）；
     还有同一批盘口上盘口首次中间价自己的 Brier（复盘没有算这些）。

用法: PYTHONPATH=<仓库>/src python probe_football_observation_review_statistics.py <仓库> <输出.json>
"""
import importlib.util
import json
import random
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from polymarket861 import pregame_evidence, store

REPO = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("replay_decisions", REPO / "scripts/replay_pregame_decisions.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

SCAN = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
KICK = SCAN + timedelta(hours=2)
N = 400
HALF_SPREAD = 0.01
SEAL = "c" * 64


def clip(x):
    return min(0.97, max(0.03, x))


def context(game, held):
    row = {"state": "clear", "source": "probe receipt", "sha256": "f" * 64,
           "observed_at": store.iso(SCAN - timedelta(minutes=5)), "valid_until": store.iso(KICK)}
    checks = {dim: {side: dict(row) for side in pregame_evidence.SIDES} for dim in pregame_evidence.DIMENSIONS}
    for side, lineup in checks["lineups"].items():
        lineup.update(state="confirmed", players=[f"{side}-{i}" for i in range(11)])
    if held:
        checks["availability"]["home"] = {"state": "unassessed", "reason": "reported_absence_outside_priced_arms"}
    return pregame_evidence.make_context(sport="football", game_id=game, home="H", away="A", seal=SEAL, kickoff=KICK,
                                         as_of=SCAN - timedelta(minutes=5), valid_until=KICK, checks=checks)


def world(kind, seed):
    rng = random.Random(seed)
    rows, truth = [], {}
    for i in range(N):
        p = rng.uniform(0.25, 0.75)
        mid = clip(p + rng.gauss(0, 0.03))
        informed = clip(p + rng.gauss(0, 0.02))
        blind = clip(mid + rng.gauss(0, 0.06))
        close = clip(p + rng.gauss(0, 0.01))
        won = rng.random() < p
        held = rng.random() < 0.5
        model = {"none": blind, "all": informed, "gate_useful": blind if held else informed}[kind]
        game = f"epl/2026-27/h{i}/a{i}"
        ctx = context(game, held)
        gate = pregame_evidence.evaluate(ctx, sport="football", game_id=game, kickoff=KICK, home="H", away="A",
                                         seal=SEAL, now=SCAN)
        assert gate["eligible"] is (not held)
        for token, opposite, side_mid, side_model, side_close, payout, outcome in (
                (f"{i}a", f"{i}b", mid, model, close, 1 if won else 0, "Over"),
                (f"{i}b", f"{i}a", 1 - mid, 1 - model, 1 - close, 0 if won else 1, "Under")):
            ask = round(side_mid + HALF_SPREAD, 4)
            cost = round(ask + 0.05 * ask * (1 - ask), 6)
            rows.append({"sport": "football", "league": "epl", "game_id": game, "fixture": f"slug-{i}",
                         "home": "H", "away": "A", "kickoff": store.iso(KICK), "market_slug": f"slug-{i}-total-2pt5",
                         "condition": f"c{i}", "token": token, "opposite": opposite, "outcome": outcome,
                         "family": "total", "line": "2.5", "rule": "a" * 64, "horizon": "T-24h", "seal": SEAL,
                         "model": str(round(side_model, 4)), "quoted": store.iso(SCAN - timedelta(seconds=20)),
                         "price": str(ask), "midpoint": str(round(side_mid, 4)), "executable_cost": str(cost),
                         "decision_at": store.iso(SCAN), "decision_evidence": ctx, "decision_gate": gate,
                         "quote_hashes": ["1" * 64, "2" * 64], "gamma_hash": "3" * 64})
            truth[("football", game, f"c{i}", token)] = dict(
                payout=payout, close=round(side_close, 4), ask=ask, cost=cost, model=round(side_model, 4),
                mid=round(side_mid, 4), held=held, first_side=token.endswith("a"))
    return rows, truth


def analyse(kind, label, seed=20261201):
    rows, truth = world(kind, seed)
    scan = {"schema": "pregame-decision-audit-v1", "candidate_coverage": "complete-v2", "checked_at": store.iso(SCAN),
            "football_feed_checked_at": store.iso(SCAN), "research_picks": [], "evidence_candidates": [],
            "football_model_market_observations": rows}

    def outcomes(records, sport, database, cutoff, *, skip=(), closes=None):
        results = {}
        for rec in records:
            key = tool.market_key(rec["row"])
            if rec["row"]["sport"] != sport or key not in truth:
                continue
            results[key] = {"payout": str(truth[key]["payout"]), "observed_at": store.iso(KICK + timedelta(hours=2))}
            if closes is not None:
                closes[key] = {"midpoint": str(truth[key]["close"]), "observed_at": store.iso(KICK - timedelta(seconds=30)),
                               "sha256": "0" * 64}
        return results, {}

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "runtime.sqlite3").write_bytes(b"")
        with patch.object(tool, "native_outcomes", side_effect=outcomes):
            report = tool.replay([scan], football_archive=[root], cutoff=store.iso(KICK + timedelta(hours=4)))
    stage = report["stages"]["football_observation"]
    summary = {}
    for group in ("admitted", "held"):
        g = stage[group]
        summary[group] = {
            "unique_games": g["unique_games"], "first_observation_market_directions": g["first_observation_market_directions"],
            "first_settled_with_cost": g["first_settled_with_cost"],
            "mean_hypothetical_net_per_share": g["mean_hypothetical_net_per_share"],
            "mean_brier_first_observation": g["mean_brier_first_observation"],
            "entry_price_bands": [{k: b[k] for k in ("share_price_interval", "first_directions", "mean_hypothetical_net_per_share",
                                                     "mean_closing_mid_minus_first_ask", "mean_predicted_probability",
                                                     "actual_win_frequency")} for b in g["entry_price_bands"]],
        }
    fields = sorted(k for k in stage["admitted"] if "gap" in k or "minus" in k or "market" in k)

    def mean(xs):
        xs = list(xs)
        return round(sum(xs) / len(xs), 5) if xs else None

    def spread(xs):
        xs = list(xs)
        if len(xs) < 2:
            return None
        m = sum(xs) / len(xs)
        return round((sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5, 5)

    extra = {}
    for group, held in (("admitted", False), ("held", True)):
        mine = [t for t in truth.values() if t["held"] is held]
        chosen = [t for t in mine if t["model"] - t["cost"] >= 0.03]
        one = [t for t in mine if t["first_side"]]
        extra[group] = {
            "all_directions_mean_payout_minus_cost": mean(t["payout"] - t["cost"] for t in mine),
            "directions_where_model_exceeds_cost_by_3pp": len(chosen),
            "mean_payout_minus_cost_when_model_exceeds_cost_by_3pp": mean(t["payout"] - t["cost"] for t in chosen),
            "mean_close_minus_ask_when_model_exceeds_cost_by_3pp": mean(t["close"] - t["ask"] for t in chosen),
            "sd_payout_minus_cost_when_model_exceeds_cost_by_3pp": spread(t["payout"] - t["cost"] for t in chosen),
            "sd_close_minus_ask_when_model_exceeds_cost_by_3pp": spread(t["close"] - t["ask"] for t in chosen),
            "model_brier_one_row_per_market": mean((t["model"] - t["payout"]) ** 2 for t in one),
            "first_mid_brier_one_row_per_market": mean((t["mid"] - t["payout"]) ** 2 for t in one),
        }
    return {"world": label, "replay_output": summary, "replay_fields_conditioned_on_model_gap": fields,
            "not_in_replay_output": extra}


def main(out):
    results = [analyse("none", "世界一：模型处处没有信息，闸门与此无关"),
               analyse("all", "世界二：模型处处有信息，闸门与此无关"),
               analyse("gate_useful", "世界三：闸门有用（通过的比赛模型有信息，被拦的比赛没有）")]
    headline = [{"world": r["world"],
                 "replay_admitted_mean_net": r["replay_output"]["admitted"]["mean_hypothetical_net_per_share"][:9],
                 "replay_held_mean_net": r["replay_output"]["held"]["mean_hypothetical_net_per_share"][:9],
                 "direct_admitted_net_when_model_likes": r["not_in_replay_output"]["admitted"]["mean_payout_minus_cost_when_model_exceeds_cost_by_3pp"],
                 "direct_held_net_when_model_likes": r["not_in_replay_output"]["held"]["mean_payout_minus_cost_when_model_exceeds_cost_by_3pp"],
                 "direct_admitted_close_minus_ask_when_model_likes": r["not_in_replay_output"]["admitted"]["mean_close_minus_ask_when_model_exceeds_cost_by_3pp"],
                 "direct_held_close_minus_ask_when_model_likes": r["not_in_replay_output"]["held"]["mean_close_minus_ask_when_model_exceeds_cost_by_3pp"]}
                for r in results]
    identity = {
        "claim": "一个盘口的两个方向都被记下、又落在同一组（闸门按比赛判定）时，两侧的 (兑付 − 含费成本) 之和恒等于 "
                 "1 − (两侧含费成本之和)，与赛果无关、与模型无关；所以每组的平均值只取决于价差和手续费。",
        "replay_means_by_world": headline,
        "replay_headline_identical_across_worlds": len({(h["replay_admitted_mean_net"], h["replay_held_mean_net"]) for h in headline}) == 1,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"identity": identity, "worlds": results}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    for h in headline:
        print(json.dumps(h, ensure_ascii=False))
    print("复盘的两个组均值在三个世界里完全相同:", identity["replay_headline_identical_across_worlds"])
    for r in results:
        print(r["world"])
        for group in ("admitted", "held"):
            g = r["replay_output"][group]
            print("  复盘", group, "Brier", g["mean_brier_first_observation"][:8],
                  "| 各价位段每份假设损益", [(b["share_price_interval"], b["first_directions"], (b["mean_hypothetical_net_per_share"] or "")[:8]) for b in g["entry_price_bands"]])
            print("  直接算", group, json.dumps(r["not_in_replay_output"][group], ensure_ascii=False))
        print("  复盘里按模型与盘口差距分组的字段:", r["replay_fields_conditioned_on_model_gap"])


if __name__ == "__main__":
    main(sys.argv[2])
