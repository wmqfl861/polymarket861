"""上一轮 R1-2 的复查：把仓库现在的赔率判定函数，套在仓库自带的 1,642 本真实订单簿上。

输入是 tests/fixtures/nba/market-lines-20261128.zip（11 场 NBA 赛前，每次返回都带请求时刻、
收件时刻和 HTTP Date）。对每一本订单簿原样调用 polymarket861.sports_odds_quotes._book
（被审核的那个检出，不改源码；本轮是 main 4bba9ed，上一轮是 b809841）。与更早一轮的探针不同的是，这次“本机收到时刻”用原件自己记录的收件时刻，
HTTP 是否新鲜交给仓库自己的 market_provider.fresh_observation 判断，不再由探针假定。

上一轮的结果（main 4d74094）：原样判为有效 494 本；只把订单簿时间线放宽到 15 分钟是 810 本。
上一轮写下的通过条件：改用 HTTP 回执判断新鲜度之后，有效数应当在 810 上下。

另外量一件新事：现在每条赔率的展示有效期是“收件后 6 分钟、订单簿最后变动后 15 分钟、开赛”三者的
最早值，采集每 5 分钟一次。算一下有多少本合格订单簿的有效期撑不到下一次采集。

用法: PYTHONPATH=<仓库>/src python probe_sports_odds_book_rule_on_real_books.py <zip> <输出.json>
"""
import collections
import json
import sys
import zipfile
from datetime import timedelta

from polymarket861 import market_provider as api
from polymarket861 import sports_odds_quotes as quotes


def main(archive, out):
    z = zipfile.ZipFile(archive)
    states = collections.Counter()
    http_fresh = collections.Counter()
    by_game = []
    short_lived = 0
    ok_total = 0
    for record in json.loads(z.read("manifest.json")):
        event = json.loads(z.read(record["gamma"]["path"]))
        clob = record["clob"]
        reply = api.Reply(b"", clob["sent"], clob["received"], clob["headers"], clob["url"])
        fresh = api.fresh_observation(reply)
        http_fresh[bool(fresh)] += 1
        received = api.moment(clob["received"])
        condition = {}
        for market in event["markets"]:
            for token in json.loads(market["clobTokenIds"]):
                condition[token] = market["conditionId"]
        local = collections.Counter()
        for raw in json.loads(z.read(clob["path"])):
            market = {"condition_id": condition[raw["asset_id"]], "kickoff": event["startTime"]}
            quote = quotes._book(raw, market, received, fresh, {})
            local[quote["state"]] += 1
            if quote["state"] == "ok":
                ok_total += 1
                if api.moment(quote["valid_until"]) - received < timedelta(minutes=5):
                    short_lived += 1
        states.update(local)
        by_game.append({"slug": event["slug"], "http_fresh": bool(fresh), "states": dict(sorted(local.items()))})
    total = sum(states.values())
    result = {
        "source": "tests/fixtures/nba/market-lines-20261128.zip",
        "function": "polymarket861.sports_odds_quotes._book @ main 4bba9ed",
        "constants": {"MAX_BOOK_AGE_seconds": quotes.MAX_BOOK_AGE.total_seconds(),
                      "DISPLAY_TTL_seconds": quotes.DISPLAY_TTL.total_seconds(),
                      "MAX_SPREAD": str(quotes.MAX_SPREAD)},
        "http_replies_judged_fresh_by_repo": {str(k): v for k, v in http_fresh.items()},
        "books": total,
        "states": dict(sorted(states.items())),
        "ok_share": round(states.get("ok", 0) / total, 4),
        "earlier_round_main_4d74094": {"ok_as_is": 494, "ok_with_15min_line": 810},
        "previous_round_main_b809841": {"ok": 810, "ok_books_whose_validity_ends_before_next_5min_collection": 14},
        "ok_books_whose_validity_ends_before_next_5min_collection": short_lived,
        "ok_books_short_lived_share": round(short_lived / ok_total, 4) if ok_total else None,
        "by_game": by_game,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "by_game"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
