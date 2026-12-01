"""PR #11 写下的“六周观察读法”按字面执行，在闸门毫无用处的世界里会得出什么结论。

读法原文（docs/PREGAME-DECISION-REPLAY.md）：主读数取模型概率减含费成本不低于 3 个百分点的方向，
算“收盘中价减选定观测卖一价”；六周后，有未计价伤停的一层主读数为负且区间上端低于零，提请继续拦截；
为正且区间下端高于零，提请研究放行；其余继续收样。

做法分两步，汇总算法都是仓库原样的 football_observation_review.summarize()：

  第一步（与开发方交接文档的表对上号）：沿用上一轮探针 9 的三个模拟世界、同一随机种子 20261201、
  每个世界 400 场，经仓库原样的 replay() 走一遍，取 stages.football_observation.model_edge_review，
  打印通过组、拦截组和各伤停层的主读数与区间，再按读法原文给出结论。

  第二步（看读法的误判率）：同样的三个世界各换 300 个随机种子，每次 400 场或 150 场，直接把行喂给
  summarize()，统计三种判法各自得出“继续拦截”“研究放行”“继续收样”的次数：
    A. 读法原文：未计价伤停层的主读数与零比较；
    B. 把同一读数换成“未计价伤停层减两队无伤停层”的差，区间用按比赛整块重抽样（两层各自重抽）；
    C. 仍与零比较，但把入场价从卖一价换成当时中价（去掉半个价差）。

三个世界（与探针 9 相同）：真实概率 p 在 0.25 到 0.75 之间均匀取；首次中价 = p + 噪声(0.03)，买卖价差 0.02；
含费成本 = 卖一价 + 0.05 × 卖一价 × (1 − 卖一价)；收盘中价 = p + 噪声(0.01)；一半比赛主队有一条未计价伤停。
  世界一：模型处处没有信息（模型概率 = 首次中价 + 噪声 0.06），伤停与模型好坏无关；
  世界二：模型处处有信息（模型概率 = p + 噪声 0.02），伤停与模型好坏无关；
  世界三：闸门有用，无伤停的比赛模型有信息，有未计价伤停的比赛模型没有信息。
噪声大小是假设的，真实盘口的要等观测数据；这里只看判法的性质，不预测真实结果。

用法: PYTHONPATH=<仓库>/src python probe_six_week_readout_rule.py <仓库> <输出.json>
"""
import importlib.util
import json
import random
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from polymarket861 import football_observation_review as review
from polymarket861 import pregame_evidence, store

REPO = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("replay_decisions", REPO / "scripts/replay_pregame_decisions.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

SCAN = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
KICK = SCAN + timedelta(hours=2)
HALF_SPREAD = 0.01
SEAL = "c" * 64
WORLDS = (("none", "世界一：模型处处没有信息，伤停与此无关"),
          ("all", "世界二：模型处处有信息，伤停与此无关"),
          ("gate_useful", "世界三：闸门有用（有未计价伤停的比赛模型没有信息）"))
HELD = "home_unpriced_no_team_direction"
CLEAR = "both_clear"


def clip(x):
    return min(0.97, max(0.03, x))


def draws(kind, seed, games):
    """与探针 9 的 world() 同一生成顺序。"""
    rng = random.Random(seed)
    for i in range(games):
        p = rng.uniform(0.25, 0.75)
        mid = clip(p + rng.gauss(0, 0.03))
        informed = clip(p + rng.gauss(0, 0.02))
        blind = clip(mid + rng.gauss(0, 0.06))
        close = clip(p + rng.gauss(0, 0.01))
        won = rng.random() < p
        held = rng.random() < 0.5
        model = {"none": blind, "all": informed, "gate_useful": blind if held else informed}[kind]
        yield i, mid, model, close, won, held


def sides(i, mid, model, close, won):
    for token, side_mid, side_model, side_close, payout, outcome in (
            (f"{i}a", mid, model, close, 1 if won else 0, "Over"),
            (f"{i}b", 1 - mid, 1 - model, 1 - close, 0 if won else 1, "Under")):
        ask = round(side_mid + HALF_SPREAD, 4)
        cost = round(ask + 0.05 * ask * (1 - ask), 6)
        yield token, round(side_mid, 4), round(side_model, 4), round(side_close, 4), payout, outcome, ask, cost


# ---------- 第一步：经 replay() ----------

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


def through_replay(kind, seed=20261201, games=400):
    rows, truth = [], {}
    for i, mid, model, close, won, held in draws(kind, seed, games):
        game = f"epl/2026-27/h{i}/a{i}"
        ctx = context(game, held)
        gate = pregame_evidence.evaluate(ctx, sport="football", game_id=game, kickoff=KICK, home="H", away="A",
                                         seal=SEAL, now=SCAN)
        for token, s_mid, s_model, s_close, payout, outcome, ask, cost in sides(i, mid, model, close, won):
            opposite = f"{i}b" if token.endswith("a") else f"{i}a"
            rows.append({"sport": "football", "league": "epl", "game_id": game, "fixture": f"slug-{i}",
                         "home": "H", "away": "A", "kickoff": store.iso(KICK), "market_slug": f"slug-{i}-total-2pt5",
                         "condition": f"c{i}", "token": token, "opposite": opposite, "outcome": outcome,
                         "family": "total", "line": "2.5", "rule": "a" * 64, "horizon": "T-24h", "seal": SEAL,
                         "model": str(s_model), "quoted": store.iso(SCAN - timedelta(seconds=20)),
                         "price": str(ask), "midpoint": str(s_mid), "executable_cost": str(cost),
                         "decision_at": store.iso(SCAN), "decision_evidence": ctx, "decision_gate": gate,
                         "quote_hashes": ["1" * 64, "2" * 64], "gamma_hash": "3" * 64})
            truth[("football", game, f"c{i}", token)] = {"payout": payout, "close": s_close}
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
                closes[key] = {"midpoint": str(truth[key]["close"]),
                               "observed_at": store.iso(KICK - timedelta(seconds=30)), "sha256": "0" * 64}
        return results, {}

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "runtime.sqlite3").write_bytes(b"")
        with patch.object(tool, "native_outcomes", side_effect=outcomes):
            report = tool.replay([scan], football_archive=[root], cutoff=store.iso(KICK + timedelta(hours=4)))
    return report["stages"]["football_observation"]["model_edge_review"]


# ---------- 第二步：直接喂 summarize() ----------

def direct_rows(kind, seed, games):
    at = store.iso(SCAN)
    for i, mid, model, close, won, held in draws(kind, seed, games):
        states = {"home": "unpriced_absence" if held else "clear", "away": "clear"}
        for token, s_mid, s_model, s_close, payout, outcome, ask, cost in sides(i, mid, model, close, won):
            yield {"league": "epl", "game_id": f"g{i}", "condition": f"c{i}", "token": token,
                   "kickoff": store.iso(KICK), "at": at, "first_archived_at": at, "family": "total",
                   "market_side": None, "outcome": outcome, "eligible": not held, "availability_states": states,
                   "model_probability": str(s_model), "entry_price": str(ask), "first_midpoint": str(s_mid),
                   "executable_cost": str(cost), "closing_quote": {"midpoint": str(s_close)},
                   "settlement": {"payout": str(payout)}, "hypothetical_net_per_share": str(payout - cost)}


def verdict(mean, interval):
    if mean is None or interval is None:
        return "继续收样"
    if mean < 0 and interval[1] < 0:
        return "继续拦截"
    if mean > 0 and interval[0] > 0:
        return "研究放行"
    return "继续收样"


def stratum(rows, name):
    """summarize() 选出的同一批方向（优势至少 3 个百分点、落在指定伤停层），按比赛归组。"""
    games = {}
    for row in rows:
        ask, cost = float(row["entry_price"]), float(row["executable_cost"])
        if float(row["model_probability"]) - cost < 0.03:
            continue
        layer = HELD if row["availability_states"]["home"] == "unpriced_absence" else CLEAR
        if layer != name:
            continue
        close = float(row["closing_quote"]["midpoint"])
        games.setdefault(row["game_id"], []).append((close - ask, close - float(row["first_midpoint"])))
    return [games[k] for k in sorted(games)]


def block_bootstrap(groups, column, rng, samples=2000):
    sums = np.array([sum(v[column] for v in g) for g in groups], dtype=float)
    sizes = np.array([len(g) for g in groups])
    picks = rng.integers(len(groups), size=(samples, len(groups)))
    return sums[picks].sum(axis=1) / sizes[picks].sum(axis=1)


def judge_once(kind, seed, games):
    rows = list(direct_rows(kind, seed, games))
    summary = review.summarize(rows, store.iso(KICK + timedelta(hours=4)))
    layers = summary["edge_at_least_3pp"]["by_availability"]
    held = layers.get(HELD, {}).get("closing_mid_minus_entry_ask", {})
    a = verdict(float(held["mean"]) if held.get("mean") else None, held.get("game_bootstrap_ci95"))
    held_groups, clear_groups = stratum(rows, HELD), stratum(rows, CLEAR)
    if len(held_groups) < 2 or len(clear_groups) < 2:
        return a, "继续收样", "继续收样"
    rng = np.random.default_rng(review.BOOTSTRAP_SEED)
    mean_of = lambda groups, col: sum(v[col] for g in groups for v in g) / sum(len(g) for g in groups)
    diff = block_bootstrap(held_groups, 0, rng) - block_bootstrap(clear_groups, 0, rng)
    b = verdict(mean_of(held_groups, 0) - mean_of(clear_groups, 0), np.percentile(diff, [2.5, 97.5]).tolist())
    mid = block_bootstrap(held_groups, 1, rng)
    c = verdict(mean_of(held_groups, 1), np.percentile(mid, [2.5, 97.5]).tolist())
    return a, b, c


def main(out):
    result = {"rule_text": "未计价伤停层的主读数为负且区间上端低于零，提请继续拦截；为正且区间下端高于零，提请研究放行；其余继续收样",
              "step1_through_replay_seed_20261201_400_games": [], "step2_verdict_counts": []}
    for kind, label in WORLDS:
        summary = through_replay(kind)
        layers = summary["edge_at_least_3pp"]["by_availability"]
        row = {"world": label}
        for name, source in (("通过组", summary["edge_at_least_3pp"]["by_gate"]["admitted"]),
                             ("拦截组", summary["edge_at_least_3pp"]["by_gate"]["held"]),
                             ("两队无伤停层 both_clear", layers.get(CLEAR)),
                             ("主队未计价伤停层 home_unpriced_no_team_direction", layers.get(HELD))):
            m = source["closing_mid_minus_entry_ask"]
            row[name] = {"directions": m["directions"], "games": m["games"], "mean": round(float(m["mean"]), 5),
                         "ci95": [round(x, 5) for x in m["game_bootstrap_ci95"]],
                         "verdict_by_written_rule": verdict(float(m["mean"]), m["game_bootstrap_ci95"])}
        row["layers_present"] = sorted(layers)
        result["step1_through_replay_seed_20261201_400_games"].append(row)
        print(label)
        for name in list(row)[1:-1]:
            print("  ", name, json.dumps(row[name], ensure_ascii=False))
    seeds = range(1, 301)
    for games in (400, 150):
        for kind, label in WORLDS:
            counts = {rule: {"继续拦截": 0, "研究放行": 0, "继续收样": 0} for rule in ("A_written_rule_vs_zero",
                      "B_difference_vs_both_clear", "C_vs_zero_from_entry_mid")}
            for seed in seeds:
                for rule, answer in zip(counts, judge_once(kind, seed, games), strict=True):
                    counts[rule][answer] += 1
            result["step2_verdict_counts"].append({"world": label, "games_per_run": games, "runs": len(seeds), **counts})
            print(f"{label} | 每次 {games} 场 × {len(seeds)} 次")
            for rule, tally in counts.items():
                print("  ", rule, json.dumps(tally, ensure_ascii=False))
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
        f.write("\n")


if __name__ == "__main__":
    main(sys.argv[2])
