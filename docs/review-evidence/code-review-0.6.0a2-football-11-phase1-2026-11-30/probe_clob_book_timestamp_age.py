"""订单簿的 timestamp 字段，离服务器返回这一刻有多久？

用仓库自带的真实 NBA 赛前原件（tests/fixtures/nba/market-lines-20261128.zip：11 场比赛，
每场一次批量订单簿请求及其 HTTP Date 头），逐本订单簿计算
“HTTP Date 减 订单簿 timestamp”的秒数，并按 60 秒、15 分钟两条线统计。
60 秒是十一联赛盘口探针和赔率采集判“过期”的线，15 分钟是现役推荐扫描接受的线。
另按“距开赛分钟数”和盘口类型拆开，看是否只在冷门时段或冷门盘口出现。

仓库里还有同一晚稍后的第二份原件（tests/fixtures/nba/market-collector-20261128T0126Z.zip，5 场）。
两份原件里重复出现的 token，可以直接检验 timestamp 的含义：如果它是“服务器回答的时刻”，
第二次取到的值一定比第一次新；如果它是“这本订单簿最后一次变动的时刻”，没人动过的簿子两次应当一模一样。

这是一个晚上的两次快照（2026-11-28 01:13:56 UTC 及约 12 分钟后），只能说明量级和字段含义，
不能代替部署机上的连续观测。

用法: python -I probe_clob_book_timestamp_age.py <market-lines-20261128.zip> <market-collector-20261128T0126Z.zip> <输出.json>
"""
import collections
import json
import statistics
import sys
import zipfile
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def moment(value):
    n = float(value)
    return datetime.fromtimestamp(n / 1000 if n >= 1e12 else n, UTC)


def share(values, limit):
    return round(sum(v > limit for v in values) / len(values), 4) if values else None


def repeated(first_archive, second_archive):
    """同一 token 在两份原件里各出现一次：比较 hash、timestamp 和挂单内容。"""
    a, b = zipfile.ZipFile(first_archive), zipfile.ZipFile(second_archive)
    first = {}
    for name in a.namelist():
        if name.endswith("/clob.json"):
            for book in json.loads(a.read(name)):
                first[book["asset_id"]] = book
    out = {"tokens_in_both": 0, "hash_unchanged": 0, "hash_unchanged_and_timestamp_identical": 0,
           "hash_unchanged_and_levels_identical": 0, "hash_changed": 0, "hash_changed_but_timestamp_identical": 0}
    advance, second_latest = [], 0.0
    for name in b.namelist():
        if not name.endswith("/clob.json"):
            continue
        for book in json.loads(b.read(name)):
            second_latest = max(second_latest, float(book["timestamp"]))
            old = first.get(book["asset_id"])
            if old is None:
                continue
            out["tokens_in_both"] += 1
            same_time = old["timestamp"] == book["timestamp"]
            if old["hash"] == book["hash"]:
                out["hash_unchanged"] += 1
                out["hash_unchanged_and_timestamp_identical"] += same_time
                out["hash_unchanged_and_levels_identical"] += (old["bids"], old["asks"]) == (book["bids"], book["asks"])
            else:
                out["hash_changed"] += 1
                out["hash_changed_but_timestamp_identical"] += same_time
                advance.append((float(book["timestamp"]) - float(old["timestamp"])) / 1000)
    first_latest = max(float(book["timestamp"]) for book in first.values())
    out["latest_book_timestamp_first"] = moment(first_latest).isoformat()
    out["latest_book_timestamp_second"] = moment(second_latest).isoformat()
    out["minutes_between_snapshots_at_least"] = round((second_latest - first_latest) / 60000, 1)
    if advance:
        out["timestamp_advance_seconds_when_hash_changed"] = {"min": round(min(advance), 1), "max": round(max(advance), 1)}
    return out


def main(archive, second, out):
    z = zipfile.ZipFile(archive)
    manifest = json.loads(z.read("manifest.json"))
    games, ages, two_sided_ages = [], [], []
    by_kind = collections.defaultdict(list)
    for record in manifest:
        clob = record["clob"]
        served = parsedate_to_datetime(clob["headers"]["date"])
        event = json.loads(z.read(record["gamma"]["path"]))
        start = datetime.fromisoformat(event["startTime"].replace("Z", "+00:00"))
        kind = {}
        for market in event["markets"]:
            for token in json.loads(market["clobTokenIds"]):
                kind[token] = market.get("sportsMarketType") or "unknown"
        books = json.loads(z.read(clob["path"]))
        local, local_kind = [], collections.defaultdict(list)
        for book in books:
            age = (served - moment(book["timestamp"])).total_seconds()
            local.append(age)
            local_kind[kind.get(book["asset_id"], "unknown")].append(age)
            by_kind[kind.get(book["asset_id"], "unknown")].append(age)
            if book.get("bids") and book.get("asks"):
                two_sided_ages.append(age)
        ages.extend(local)
        games.append({
            "event": record["event_id"],
            "slug": event.get("slug"),
            "served_at": served.isoformat(),
            "minutes_to_start": round((start - served).total_seconds() / 60),
            "cache": clob["headers"].get("cf-cache-status"),
            "age_header": clob["headers"].get("age"),
            "books": len(local),
            "over_60s": sum(a > 60 for a in local),
            "over_15min": sum(a > 900 for a in local),
            "median_age_s": round(statistics.median(local), 1),
            "max_age_s": round(max(local), 1),
            "min_age_s": round(min(local), 1),
            "by_market_type": {
                k: {"books": len(v), "over_60s": sum(a > 60 for a in v),
                    "median_age_s": round(statistics.median(v), 1)}
                for k, v in sorted(local_kind.items())
            },
        })

    quantiles = statistics.quantiles(ages, n=20)
    result = {
        "source": "tests/fixtures/nba/market-lines-20261128.zip",
        "books": len(ages),
        "two_sided_books": len(two_sided_ages),
        "age_seconds": {"min": round(min(ages), 1), "p05": round(quantiles[0], 1), "p25": round(quantiles[4], 1),
                        "p50": round(statistics.median(ages), 1), "p75": round(quantiles[14], 1),
                        "p95": round(quantiles[18], 1), "max": round(max(ages), 1)},
        "share_older_than_60s": share(ages, 60),
        "share_older_than_15min": share(ages, 900),
        "two_sided_share_older_than_60s": share(two_sided_ages, 60),
        "two_sided_share_older_than_15min": share(two_sided_ages, 900),
        "by_market_type": {
            k: {"books": len(v), "share_older_than_60s": share(v, 60),
                "share_older_than_15min": share(v, 900), "median_age_s": round(statistics.median(v), 1)}
            for k, v in sorted(by_kind.items())
        },
        "same_token_in_two_snapshots": repeated(archive, second),
        "games": games,
    }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in result.items() if k != "games"}, ensure_ascii=False, indent=1))
    for g in games:
        print(g["slug"], f"T-{g['minutes_to_start']}m", f"{g['over_60s']}/{g['books']} 超过60秒",
              f"{g['over_15min']} 超过15分钟", "中位", g["median_age_s"])


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
