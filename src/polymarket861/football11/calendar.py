"""Register versioned official schedule denominators and per-club source permissions."""

import hashlib
import json
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..store import instant, iso
from . import storage
from .registry import LEAGUES

USES = ("read", "store_facts", "retain_original", "external_model")

NFF_REGULAR_SEASONS = {
    "2024": "https://www.fotball.no/fotballdata/turnering/hjem/?fiksId=192924",
    "2025": "https://www.fotball.no/fotballdata/turnering/hjem/?fiksId=199603",
}


def label(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty identity or label")
    return value.strip()


def https(value):
    url = urlsplit(label(value))
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("expected a public HTTPS source")
    return url.hostname.removeprefix("www.")


def round_key(game, code):
    if game.get("round"):
        return str(game["round"])
    if code != "mls":
        raise ValueError("missing official round")
    year, week, _ = (
        instant(game["kickoff"]).astimezone(ZoneInfo("America/New_York")).isocalendar()
    )
    return f"{year}-W{week:02d}"


def validate(document, *, round_only=False):
    code = document["league"]
    league = LEAGUES[code]
    season, stage = label(document["season"]), label(document["stage"])
    source_url = document["source_url"]
    source = https(source_url)
    allowed = https(league.schedule_url)
    nff_archive = (
        code == "nor" and not round_only and stage == "regular-season"
        and source_url == NFF_REGULAR_SEASONS.get(season)
    )
    if not (source == allowed or source.endswith("." + allowed) or nff_archive):
        raise ValueError("unrecognized official schedule origin")
    if round_only:
        if document.get("complete_round") is not True or document.get("complete_stage"):
            raise ValueError("expected an independently identified complete official round")
    elif document.get("complete_stage") is not True or document.get("complete_round"):
        raise ValueError("only a complete official stage can define a denominator")
    games = document["fixtures"]
    if (
        not isinstance(games, list)
        or not games
        or type(document.get("expected_fixtures")) is not int
        or document["expected_fixtures"] != len(games)
    ):
        raise ValueError("expected_fixtures must equal the published list length")
    if nff_archive and len(games) != 240:
        raise ValueError("the NFF historical regular season has 240 fixtures")
    identifiers, linked, clubs = set(), set(), set()
    for g in games:
        match_id = label(g["fixture_id"])
        if match_id in identifiers:
            raise ValueError("duplicate official fixture")
        identifiers.add(match_id)
        home, away = label(g["home_id"]), label(g["away_id"])
        if home == away:
            raise ValueError("duplicate team")
        clubs.update((home, away))
        stamp = instant(g["kickoff"])
        try:
            zone = ZoneInfo(label(g["venue_timezone"]))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("invalid venue timezone") from exc
        if nff_archive and (
            zone.key != "Europe/Oslo" or str(stamp.astimezone(zone).year) != season
        ):
            raise ValueError("fixture clock outside the NFF historical season or venue timezone")
        if (
            datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00")).utcoffset()
            != stamp.astimezone(zone).utcoffset()
        ):
            # UTC is a supported interchange form; a supplied nonzero offset must match the venue.
            if (
                datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00"))
                .utcoffset()
                .total_seconds()
                != 0
            ):
                raise ValueError("kickoff offset conflicts with venue timezone")
        if g.get("neutral") is not None and type(g["neutral"]) is not bool:
            raise ValueError("neutral must be true, false or null")
        round_key(g, code)
        for key in ("bsd_event_id", "gamma_slug"):
            val = g.get(key)
            if val is None:
                continue
            if (key, val) in linked or (
                key == "bsd_event_id" and (type(val) is not int or val <= 0)
            ):
                raise ValueError("invalid or duplicate source identity")
            if key == "gamma_slug" and not label(val).startswith(code + "-"):
                raise ValueError("foreign Gamma fixture")
            linked.add((key, val))
    return code, season, stage, clubs


def register_calendar(db, raw, received_at):
    data = json.loads(raw)
    code, season, stage, clubs = validate(data)
    sha = hashlib.sha256(raw).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT sha,received_at FROM calendars WHERE league=? AND season=? AND stage=? "
            "ORDER BY received_at DESC,rowid DESC LIMIT 1",
            (code, season, stage),
        ).fetchone()
        if previous and sha == previous["sha"]:
            received_at = previous["received_at"]
        else:
            db.execute(
                "INSERT INTO calendars VALUES(?,?,?,?,?,?)",
                (code, season, stage, received_at, sha, raw),
            )
    return {
        "league": code,
        "season": season,
        "stage": stage,
        "fixtures": len(data["fixtures"]),
        "clubs": len(clubs),
        "source_sha256": sha,
        "received_at": received_at,
    }


def register_rights(db, raw, received_at):
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected a nonempty list of club permissions")
    with db:
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            league, season, club = (
                row["league"],
                label(row["season"]),
                label(row["club_id"]),
            )
            if league not in LEAGUES:
                raise ValueError("unknown league")
            domain = https(row["source_url"])
            https(row["terms_url"])
            uses = row["uses"]
            if set(uses) != set(USES) or any(
                v not in ("yes", "no", "unknown") for v in uses.values()
            ):
                raise ValueError(
                    "each of the four permissions must be explicitly recorded"
                )
            label(row["reviewed_by"])
            label(row["terms_version"])
            body = json.dumps(row, sort_keys=True, ensure_ascii=False)
            sha = hashlib.sha256(body.encode()).hexdigest()
            previous = db.execute(
                "SELECT sha FROM club_rights WHERE league=? AND season=? AND club=? AND domain=? "
                "ORDER BY received_at DESC,rowid DESC LIMIT 1",
                (league, season, club, domain),
            ).fetchone()
            if not previous or sha != previous[0]:
                db.execute(
                    "INSERT INTO club_rights VALUES(?,?,?,?,?,?,?)",
                    (league, season, club, domain, received_at, sha, body),
                )
    return {"registered": len(rows), "received_at": received_at}


def source_agrees(game, observation, source, kickoff):
    if not observation or observation["kickoff"] != kickoff:
        return False
    for side in ("home", "away"):
        identifier = game.get(f"{source}_{side}_id")
        actual = observation.get(side + "_id")
        if identifier is None or actual is None or str(actual) != str(identifier):
            return False
    return True


def coverage(db, code, at):
    if db is None:
        return None
    calendars = db.execute(
        "SELECT * FROM (SELECT *,row_number() OVER "
        "(PARTITION BY season,stage ORDER BY received_at DESC,rowid DESC) n FROM calendars "
        "WHERE league=? AND received_at<=?) WHERE n=1 ORDER BY season,stage",
        (code, at),
    )
    results = []
    scan = db.execute(
        "SELECT started,window_end,report FROM scans WHERE league=? AND finished<=? "
        "ORDER BY finished DESC,id DESC LIMIT 1",
        (code, at),
    ).fetchone()
    markets, fixtures = {}, {}
    if scan:
        markets = {g["fixture"]: g for g in json.loads(scan["report"])["fixtures"]}
        fixtures = {g["event"]: g for g in storage.latest_fixtures(db, code, at)}
    for row in calendars:
        doc = json.loads(row["document"])
        clubs = set()
        permitted = set()
        for r in db.execute(
            "SELECT * FROM (SELECT *,row_number() OVER "
            "(PARTITION BY club,domain ORDER BY received_at DESC,rowid DESC) n FROM club_rights "
            "WHERE league=? AND season=? AND received_at<=?) WHERE n=1",
            (code, row["season"], at),
        ):
            uses = json.loads(r["document"])["uses"]
            if uses["read"] == uses["store_facts"] == "yes":
                permitted.add(r["club"])
        paired = 0
        matches = (
            dict.fromkeys(("expected", "bsd", "gamma", "both"), 0) if scan else None
        )
        groups = Counter()
        for g in doc["fixtures"]:
            clubs.update((g["home_id"], g["away_id"]))
            paired += g["home_id"] in permitted and g["away_id"] in permitted
            groups[round_key(g, code)] += 1
            kick = iso(instant(g["kickoff"]))
            if scan and scan["started"] < kick <= scan["window_end"]:
                matches["expected"] += 1
                b = fixtures.get(g.get("bsd_event_id"))
                m = markets.get(g.get("gamma_slug"))
                bsd_ok = source_agrees(g, b, "bsd", kick) and not b["replaced_by"]
                gamma_ok = source_agrees(g, m, "gamma", kick)
                matches["bsd"] += bool(bsd_ok)
                matches["gamma"] += gamma_ok
                matches["both"] += bool(bsd_ok) and gamma_ok
        results.append(
            {
                "season": row["season"],
                "stage": row["stage"],
                "expected": len(doc["fixtures"]),
                "clubs": len(clubs),
                "clubs_cleared_for_local_facts": len(clubs & permitted),
                "both_clubs_cleared": paired,
                "latest_market_window_matched": matches,
                "round_counts": dict(groups),
                "source_sha256": row["sha"],
            }
        )
    return results or None


def import_file(args):
    with storage.database(args.data_dir, write=True) as db:
        raw, received = args.file.read_bytes(), iso(datetime.now(UTC))
        return (
            register_calendar if args.action == "calendar-import" else register_rights
        )(db, raw, received)


def historical_sample(db, code, season, stages, size):
    """Freeze a proportional stage/month sample from official denominators, including unmapped games."""
    strata, versions, unique = {}, {}, set()
    for stage in sorted(set(stages)):
        row = db.execute(
            "SELECT sha,document FROM calendars WHERE league=? AND season=? AND stage=? "
            "ORDER BY received_at DESC,rowid DESC LIMIT 1",
            (code, season, stage),
        ).fetchone()
        if not row:
            raise ValueError(f"missing official calendar for {code}/{season}/{stage}")
        versions[stage] = row["sha"]
        for game in json.loads(row["document"])["fixtures"]:
            fid = game["fixture_id"]
            if fid in unique:
                raise ValueError("the selected stages share an official fixture")
            unique.add(fid)
            month = (
                instant(game["kickoff"])
                .astimezone(ZoneInfo(game["venue_timezone"]))
                .strftime("%Y-%m")
            )
            key = f"football11-hist-v1|{code}|{season}|{stage}|{fid}".encode()
            strata.setdefault((stage, month), []).append(
                (hashlib.sha256(key).hexdigest(), fid, game.get("bsd_event_id"))
            )
    total, target = len(unique), min(size, len(unique))
    draw, remainder = {}, {}
    for name, games in strata.items():
        draw[name], remainder[name] = divmod(target * len(games), total)
    for name in sorted(draw, key=lambda name: (-remainder[name], name))[
        : target - sum(draw.values())
    ]:
        draw[name] += 1
    selected = [
        {"stage": g[0], "month": g[1], "official_id": i, "bsd_event_id": b}
        for g in sorted(strata)
        for _, i, b in sorted(strata[g])[: draw[g]]
    ]
    return {
        "protocol": "football11-hist-v1",
        "league": code,
        "season": season,
        "official_denominator": total,
        "target": target,
        "calendar_sha256": versions,
        "sample": selected,
        "sample_sha256": hashlib.sha256(
            json.dumps(selected, sort_keys=True).encode()
        ).hexdigest(),
    }


def sample_command(args):
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("import the official stage schedule before sampling")
        return historical_sample(db, args.league, args.season, args.stage, 100)
