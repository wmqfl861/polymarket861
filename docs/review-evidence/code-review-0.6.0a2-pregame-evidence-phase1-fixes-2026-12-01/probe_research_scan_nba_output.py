"""综合研究扫描对 NBA 的输出形状（上一轮 R1-1 / Q1-1 的通过条件），以及两条归档入口各存了什么。

调用仓库原样的 deploy/paper-automation/research/scan.py 与 research_quotes.py：
输入校验、evaluate() 的报价核验与优势计算、ranked() 的排序、screen() 的分流、archive_decisions() 的落盘
全部是真实代码。只替换三处联网的地方：
  research_quotes.live_market   （原本读 Gamma 的盘口元数据）
  watch.sample_books            （原本读两次 CLOB 订单簿）
  time.sleep                    （两次采样之间的 5 秒等待；改为把第一份订单簿的时间提前 6 秒）
比赛、球队、合约全部虚构。

输入：
  NBA 导出 4 个方向（2 场比赛各一个盘口的两侧）：
    A 大分 Over ：两个模型 0.56 / 0.57，卖一价 0.50  → 模型高于盘口 6 个百分点，两模型相差 1 个点
    B 大分 Under：两个模型 0.44 / 0.43，卖一价 0.52  → 模型低于盘口
    C 主队胜    ：两个模型 0.62 / 0.50，卖一价 0.45  → 较低的模型高于盘口 5 个点，但两模型相差 12 个点
    D 客队胜    ：两个模型 0.38 / 0.50，卖一价 0.56  → 模型低于盘口
  足球候选 2 个方向（对照用）：一个带十项齐全的赛前资料，一个不带。

跑两遍：
  1. 带 --archive-decisions（后台 pm861-decision-audit.service 的用法）
  2. 不带该参数，只设环境变量 PM861_SCAN_ARCHIVE（pm861-research-scan 入口脚本的用法）

用法: PYTHONPATH=<仓库>/src python probe_research_scan_nba_output.py <仓库> <输出.json>
"""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

REPO = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(REPO / "deploy/paper-automation/research"))

import research_quotes as quotes  # noqa: E402
import scan  # noqa: E402
from polymarket861 import pregame_evidence  # noqa: E402

SEAL = "c" * 64
NOW = datetime.now(UTC)
KICK = NOW + timedelta(hours=2)

ASKS = {"101": ("0.48", "0.50"), "102": ("0.50", "0.52"), "201": ("0.43", "0.45"), "202": ("0.54", "0.56"),
        "301": ("0.53", "0.55"), "302": ("0.44", "0.46"), "401": ("0.53", "0.55"), "402": ("0.44", "0.46")}
LABELS = {"n-total": {"101": "Over", "102": "Under"}, "n-win": {"201": "Hawks", "202": "Pistons"},
          "f-1": {"301": "Yes", "302": "No"}, "f-2": {"401": "Yes", "402": "No"}}


def nba_row(game, event, market, condition, token, opposite, family, line, outcome, home, away, n1, n2):
    return dict(game_id=game, event_id=event, market_id=market, condition=condition, token=token, opposite=opposite,
                family=family, line=line, outcome=outcome, home=home, away=away, horizon="T-60m", rule="r" * 64,
                seal=SEAL, fees_enabled=False, fee_schedule=None, kickoff=KICK.isoformat(), until=KICK.isoformat(),
                n1=n1, n2=n2)


def football_row(n, token, condition, evidence):
    return dict(league="epl", fixture=f"pm-epl-{n}", fixture_id=f"en:{n}", home=f"Home{n}", away=f"Away{n}",
                token_id=token, kickoff=KICK.isoformat(), valid_until=KICK.isoformat(), checked_at=NOW.isoformat(),
                family="moneyline", side="away", outcome="Yes", display=f"Away{n}", market_slug=f"pm-away-{n}",
                condition_id=condition, line=None, limit_price=".57", decision_evidence=evidence,
                research=dict(model_probability=".65", no_news_probability=".64", conservative_fair=".62",
                              rule_sha256="f" * 64, model_sha256=SEAL, fee_schedule={},
                              injury_evidence_state="reviewed"))


def complete_evidence(n):
    base = {"state": "clear", "source": "probe", "sha256": "f" * 64, "observed_at": NOW.isoformat(),
            "valid_until": KICK.isoformat()}
    checks = {dim: {side: base.copy() for side in pregame_evidence.SIDES} for dim in pregame_evidence.DIMENSIONS}
    for side, row in checks["lineups"].items():
        row.update(state="confirmed", players=[f"{side}-{i}" for i in range(11)])
    return pregame_evidence.make_context(sport="football", game_id=f"en:{n}", home=f"Home{n}", away=f"Away{n}",
                                         seal=SEAL, kickoff=KICK, as_of=NOW, valid_until=KICK, checks=checks)


def fake_market(row):
    tokens = LABELS[row["condition"]]
    market = {"seconds_delay": 0, "source_sha256": "gamma-" + row["condition"],
              "tokens": [{"token_id": t, "outcome": o} for t, o in tokens.items()]}
    return market, {"enabled": False}


class Books:
    """第一次调用返回 6 秒前的订单簿，第二次返回当前的；内容相同。"""

    def __init__(self):
        self.calls = 0

    def __call__(self, markets):
        self.calls += 1
        at = datetime.now(UTC) - (timedelta(seconds=6) if self.calls % 2 else timedelta(0))
        books = {}
        for m in markets:
            for t in m["tokens"]:
                bid, ask = ASKS[t["token_id"]]
                books[t["token_id"]] = dict(
                    received_at=at.isoformat(), requested_at=at.isoformat(), exchange_at=at.isoformat(),
                    bids=[{"price": bid, "size": "500"}], asks=[{"price": ask, "size": "500"}],
                    min_order_size="5", tick_size="0.01", source_sha256=f"book-{t['token_id']}-{self.calls % 2}")
        return books, []


def run(root, label, extra_args, env):
    stdout, stderr = io.StringIO(), io.StringIO()
    argv = ["scan.py", "--nba-feed", str(root / "nba.json"), "--football-feed", str(root / "football.json"),
            "--football-account", str(root / "account.json"), *extra_args]
    with patch.object(quotes, "live_market", side_effect=fake_market), \
            patch.object(quotes.watch, "sample_books", side_effect=Books()), \
            patch.object(quotes.time, "sleep", return_value=None), \
            patch.object(scan, "FOOTBALL11_SUMMARY", root / "absent-football11.json"), \
            patch.object(scan, "SPORTS_ODDS", root / "absent-odds.json"), \
            patch.dict(os.environ, env, clear=False), patch.object(sys, "argv", argv), \
            redirect_stdout(stdout), redirect_stderr(stderr):
        if not env:
            os.environ.pop("PM861_SCAN_ARCHIVE", None)
        scan.main()
    return label, json.loads(stdout.getvalue()), stderr.getvalue()


def describe(label, output, stderr, history):
    gaps = output["nba_model_market_gaps"]
    files = sorted(history.glob("*.json")) if history.exists() else []
    archived = json.loads(files[-1].read_bytes()) if files else None
    return {
        "run": label,
        "research_picks": [{k: r.get(k) for k in ("sport", "game_id", "outcome", "price", "highest_reference_price",
                                                  "valid_until", "edge")} for r in output["research_picks"]],
        "sports_in_research_picks": sorted({r["sport"] for r in output["research_picks"]}),
        "nba_model_market_gaps": [{k: g.get(k) for k in ("game_id", "family", "outcome", "basis", "n1", "n2",
                                                         "observed_ask", "fee_adjusted_cost", "n1_minus_ask",
                                                         "n2_minus_ask")} for g in gaps],
        "nba_gap_keys": sorted({k for g in gaps for k in g}),
        "nba_gap_has_reference_price_or_direction_fields": sorted(
            {k for g in gaps for k in g} & {"highest_reference_price", "valid_until", "edge", "cap", "fair", "stake",
                                             "reference_stake", "recommendation"}),
        "nba_gap_order_is_descending_min_model_minus_cost": [g["outcome"] for g in gaps],
        "evidence_holds": [{k: h.get(k) for k in ("sport", "game_id", "reasons")} for h in output["evidence_holds"]],
        "sources": output["sources"],
        "provenance_keys": sorted(output["provenance"]),
        "stderr": stderr.strip() or None,
        "archive": None if archived is None else {
            "files": len(files),
            "directory_mode": oct(history.stat().st_mode & 0o777),
            "file_mode": oct(files[-1].stat().st_mode & 0o777),
            "schema": archived["schema"],
            "research_picks": [(r["sport"], r["outcome"]) for r in archived["research_picks"]],
            "evidence_candidates": [{"sport": r["sport"], "game_id": r["game_id"], "outcome": r["outcome"],
                                     "edge": r.get("edge"), "eligible": r["decision_gate"]["eligible"],
                                     "reasons": r["decision_gate"]["reasons"]}
                                    for r in archived["evidence_candidates"]],
            "nba_gap_observations": [(r["outcome"], r.get("edge")) for r in archived["nba_gap_observations"]],
            "public_output_equals_stdout": archived["public_output"] == json.loads(json.dumps(output)),
        },
    }


def main(out):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        nba = {"schema": "sealed-nba-research-v1", "checked_at": NOW.isoformat(), "markets": [
            nba_row("nba:1", "e1", "m1", "n-total", "101", "102", "total", 205.5, "Over", "CHA", "WAS", ".56", ".57"),
            nba_row("nba:1", "e1", "m1", "n-total", "102", "101", "total", 205.5, "Under", "CHA", "WAS", ".44", ".43"),
            nba_row("nba:2", "e2", "m2", "n-win", "201", "202", "win", None, "Atlanta Hawks", "ATL", "DET", ".62", ".50"),
            nba_row("nba:2", "e2", "m2", "n-win", "202", "201", "win", None, "Detroit Pistons", "ATL", "DET", ".38", ".50"),
        ]}
        feed = dict(schema_version=1, policy_id="verified-football-recommendations-v1", checked_at=NOW.isoformat(),
                    status="ok", recommendations=[football_row(1, "301", "f-1", complete_evidence(1)),
                                                  football_row(2, "401", "f-2", None)])
        account = dict(schema="five-league-paper-risk-v1", as_of=NOW.isoformat(), state="ok",
                       evidence_mode="local_receipts", decisions=[], positions=[])
        for name, obj in (("nba.json", nba), ("football.json", feed), ("account.json", account)):
            (root / name).write_text(json.dumps(obj))
        audit_dir, wrapper_dir = root / "history-audit", root / "history-wrapper"
        runs = [
            describe(*run(root, "1 带 --archive-decisions（后台审计服务的用法）",
                          ["--archive-decisions", str(audit_dir)], {}), audit_dir),
            describe(*run(root, "2 只设环境变量 PM861_SCAN_ARCHIVE（入口脚本的用法）",
                          [], {"PM861_SCAN_ARCHIVE": str(wrapper_dir)}), wrapper_dir),
        ]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(runs, f, ensure_ascii=False, indent=1, default=str)
        f.write("\n")
    for r in runs:
        print(r["run"])
        print("  research_picks 里的项目:", r["sports_in_research_picks"], r["research_picks"])
        print("  NBA 盘口观察:", json.dumps(r["nba_model_market_gaps"], ensure_ascii=False, default=str))
        print("  NBA 行里出现的参考价／方向类字段:", r["nba_gap_has_reference_price_or_direction_fields"])
        print("  暂缓原因:", json.dumps(r["evidence_holds"], ensure_ascii=False))
        print("  归档:", json.dumps(r["archive"], ensure_ascii=False, default=str))
        print("  stderr:", r["stderr"])


if __name__ == "__main__":
    main(sys.argv[2])
