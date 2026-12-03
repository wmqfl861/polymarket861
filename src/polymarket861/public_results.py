"""Read one immutable public results edition. Retain only the consumer's first-seen clocks."""
import json
import os
import sys
from pathlib import Path

from . import shared_history_public as public
from .shared_history import _digest, _instant, _require


def run(args):
    pin = _digest(args.manifest_sha256)
    cutoff = _instant(args.as_of) if args.as_of else None
    machine, calls = public._machine(), []
    raw, files, published = public._release(machine, calls, args.dataset, args.version, pin)
    _require(cutoff is None or published <= cutoff, "public release outside as-of cutoff")
    if args.path is None:
        return json.loads(raw)
    _require(args.path in files, "unknown path in this pinned edition")
    member = files[args.path]
    body, observed = public._read_body(machine, member, published, calls, args.dataset, args.version)
    state = args.data_dir or Path(os.environ.get("PM861_DATA_DIR", Path.home() / ".polymarket861"))
    public._first_observations(state, [observed], pin)
    visible = [_instant(observed[k]) for k in ("center_first_seen_at", "consumer_first_seen_at")]
    visible += [_instant(member[k]) for k in ("source_published_at", "publisher_received_at") if member[k]]
    _require(cutoff is None or max(visible) <= cutoff, "member outside center, origin or consumer visibility")
    sys.stdout.buffer.write(body)
    return None


def register(commands):
    parser = commands.add_parser("public-results", help="从中心读取一个固定公开赛果版本")
    parser.add_argument("dataset", help="公开数据集 ID")
    parser.add_argument("version", help="固定发行版本")
    parser.add_argument("manifest_sha256", help="发行清单 SHA-256")
    parser.add_argument("--path", help="清单中的单件路径。指定后输出原始字节。")
    parser.add_argument("--as-of", help="UTC 截止时刻，读取正文时同时检查来源、中心及消费端可见时间")
    parser.set_defaults(func=run)
