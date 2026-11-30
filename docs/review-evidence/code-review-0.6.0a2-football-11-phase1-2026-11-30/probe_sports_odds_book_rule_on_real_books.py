"""把仓库自己的赔率判定函数，套在仓库自带的真实订单簿上，看 60 秒这条线挡掉多少。

输入是 tests/fixtures/nba/market-lines-20261128.zip（11 场 NBA 赛前，1,642 本真实订单簿，
每次返回都带 HTTP Date，cf-cache-status 为 DYNAMIC）。对每一本订单簿调用
polymarket861.sports_odds_quotes._book（主线 4d74094 的原函数，不改源码），
“本机收到时刻”取该次返回的 HTTP Date，fresh_http 取 True（原件的 Date 与收件时间相差不到 1 秒）。

跑两遍：
  A. 原样（BOOK_TTL = 60 秒）；
  B. 只在本进程里把 BOOK_TTL 放宽到 15 分钟（现役推荐扫描 research_quotes.py 接受的上限），其余判定不动。
两遍之差，就是“盘口本身双边、不交叉、价差不超过 0.04，只因为 60 秒内没人改单而被判过期”的数量。

用法: PYTHONPATH=<仓库>/src python probe_sports_odds_book_rule_on_real_books.py <zip> <输出.json>
"""
import collections
import json
import sys
import zipfile
from datetime import timedelta
from email.utils import parsedate_to_datetime

from polymarket861 import sports_odds_quotes as quotes


def run(archive, ttl):
    quotes.BOOK_TTL = ttl
    z = zipfile.ZipFile(archive)
    states = collections.Counter()
    by_game = []
    for record in json.loads(z.read("manifest.json")):
        event = json.loads(z.read(record["gamma"]["path"]))
        served = parsedate_to_datetime(record["clob"]["headers"]["date"])
        condition = {}
        for market in event["markets"]:
            for token in json.loads(market["clobTokenIds"]):
                condition[token] = market["conditionId"]
        local = collections.Counter()
        for raw in json.loads(z.read(record["clob"]["path"])):
            market = {"condition_id": condition[raw["asset_id"]], "kickoff": event["startTime"]}
            local[quotes._book(raw, market, served, True, {})["state"]] += 1
        states.update(local)
        by_game.append({"slug": event["slug"], "states": dict(sorted(local.items()))})
    return {"states": dict(sorted(states.items())), "by_game": by_game}


def main(archive, out):
    strict = run(archive, timedelta(seconds=60))
    relaxed = run(archive, timedelta(minutes=15))
    total = sum(strict["states"].values())
    result = {
        "source": "tests/fixtures/nba/market-lines-20261128.zip",
        "function": "polymarket861.sports_odds_quotes._book @ main 4d74094",
        "books": total,
        "A_book_ttl_60s": strict["states"],
        "B_book_ttl_15min": relaxed["states"],
        "ok_share_A": round(strict["states"].get("ok", 0) / total, 4),
        "ok_share_B": round(relaxed["states"].get("ok", 0) / total, 4),
        "valid_books_rejected_only_by_60s_rule": relaxed["states"].get("ok", 0) - strict["states"].get("ok", 0),
        "by_game_A": strict["by_game"],
        "by_game_B": relaxed["by_game"],
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if not k.startswith("by_game")}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
