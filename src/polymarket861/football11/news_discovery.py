"""Read GDELT's rolling article list once per quarter hour for the upcoming football11 teams."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
import json
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import httpx

from .. import context_feeds, league_press, store
from . import lineup_timing, storage
from .http import GDELT_ARTICLE_LIST as URL
from .team_names import ALIASES

LIMIT = 8 * 1024 * 1024
CREDIT = league_press.CREDIT
LEAD_AGE = timedelta(days=3)


def _labels(db, leagues, at):
    candidates = defaultdict(set)
    for code in leagues:
        for game in storage.latest_fixtures(db, code, store.iso(at)):
            if (game.get("status") not in lineup_timing.OPEN or game.get("replaced_by")
                    or not at < store.instant(game["kickoff"]) <= at + timedelta(days=1)):
                continue
            for side in ("home", "away"):
                name = game[side]
                if not isinstance(name, str):
                    continue
                aliases = {name, ALIASES.get(code, {}).get(name, name)}
                for candidate in aliases:
                    label = league_press._words(candidate)
                    if len(label) >= 3:
                        candidates[label].add((code, game[side + "_id"]))
    return {label: next(iter(teams)) for label, teams in candidates.items() if len(teams) == 1}


def _parse(raw, names, received):
    root = ElementTree.fromstring(raw)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None or not channel.findtext("lastBuildDate"):
        raise ValueError("invalid GDELT article-list channel")
    edition = parsedate_to_datetime(channel.findtext("lastBuildDate"))
    if not timedelta(0) <= received - store.instant(edition) <= timedelta(minutes=90):
        raise ValueError("stale or future news index edition")
    matcher = league_press._label_pattern(tuple(sorted(names)))
    items = channel.findall("item")
    found = {}
    for item in items:
        try:
            url = context_feeds._article_url(item.findtext("link"))
            indexed = store.instant(parsedate_to_datetime(item.findtext("pubDate") or ""))
            if not received - LEAD_AGE <= indexed <= edition or not url or len(url) > 2048:
                continue
            parts = urlsplit(url)
        except (AttributeError, ValueError, TypeError, OverflowError):
            continue
        title = item.findtext("title") or ""
        matches = league_press._club_matches(names, matcher, unquote(parts.path), title, (), (), parts.hostname)
        for identity, (label, via, _) in matches.items():
            key = store.digest([url, title])
            found[(*identity, key)] = {"url": url, "index_seen_at": store.iso(indexed),
                "headline_sha256": hashlib.sha256(title.encode()).hexdigest(), "label": label, "matched_via": via}
    return store.iso(edition), len(items), found


def collect(db, client, leagues, *, clock=lambda: datetime.now(UTC)):
    began = clock()
    subject = ",".join(sorted(leagues))
    slot = store.iso(began.replace(minute=began.minute // 15 * 15, second=0, microsecond=0))
    if db.execute("SELECT 1 FROM slots WHERE kind='gdelt_gal' AND subject=? AND slot=?", (subject, slot)).fetchone():
        return {"state": "already_checked", "slot": slot}
    if not storage.reserve_slot(db, "gdelt_gal", subject, slot):
        return {"state": "already_checked", "slot": slot}
    prior = db.execute("SELECT completed_at,report FROM team_news_scans WHERE leagues=? "
                       "ORDER BY slot DESC LIMIT 1", (subject,)).fetchone()
    if prior and store.instant(prior[0]) > began - timedelta(hours=1):
        previous = json.loads(prior[1])
        if previous.get("status_code") in (401, 403, 429):
            return {"state": "publisher_backoff", "slot": slot, "status_code": previous["status_code"]}
    names = _labels(db, leagues, began)
    if not names:
        return {"state": "no_identified_teams", "slot": slot}
    edition, body_sha, received, scanned, records = None, None, None, 0, {}
    report = {"state": "unavailable", "slot": slot, "source": CREDIT}
    requested = clock()
    try:
        with client.stream("GET", URL, headers={"Accept": "application/rss+xml"}, timeout=8, follow_redirects=False) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes():
                if len(chunk) > LIMIT - len(raw):
                    raise ValueError("oversize GDELT index")
                raw.extend(chunk)
        seen = clock()
        received = store.iso(seen)
        if seen < requested:
            raise ValueError("news collection clock regressed")
        body_sha = hashlib.sha256(raw).hexdigest()
        edition, scanned, records = _parse(raw, names, seen)
        report.update(state="ok", edition=edition, index_rows=scanned, team_links=len(records), received_at=received)
    except (httpx.HTTPError, ValueError, TypeError, OverflowError, ElementTree.ParseError) as exc:
        report.update(error=type(exc).__name__)
        if isinstance(exc, httpx.HTTPStatusError):
            report["status_code"] = exc.response.status_code
    with db:
        db.execute("BEGIN IMMEDIATE")
        completed = store.iso(clock())
        if completed < (received or store.iso(requested)):
            raise ValueError("news completion clock regressed")
        db.execute("INSERT INTO team_news_scans VALUES(?,?,?,?,?,?,?,?,?)",
                   (subject, slot, store.iso(requested), received, completed, edition, body_sha, scanned,
                    store.canonical(dict(report, scanned_teams=sorted(set(names.values()))))))
        db.executemany("INSERT OR IGNORE INTO team_news_leads VALUES(?,?,?,?,?,?,?)", [
            (league, team, key, edition, completed, body_sha, store.canonical(item))
            for (league, team, key), item in records.items()])
    return report


def visible(db, game, at, side):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_news_leads'").fetchone():
        return []
    since = store.iso(store.instant(at) - LEAD_AGE)
    return [dict(key=key, observed_at=known, document=json.loads(raw)) for key, known, raw in db.execute(
        "SELECT key,known_at,document FROM team_news_leads WHERE league=? AND team=? AND known_at BETWEEN ? AND ? "
        "AND CASE WHEN json_valid(document) THEN json_extract(document, '$.index_seen_at') END BETWEEN ? AND known_at "
        "ORDER BY known_at,key", (game["league"], game[side + "_id"], since, at, since))]


def apply(checks, db, game, at):
    coverage = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='team_news_scans'").fetchone():
        for checked, raw in db.execute("SELECT completed_at,report FROM team_news_scans WHERE completed_at<=? "
                                       "ORDER BY completed_at DESC LIMIT 16", (at,)):
            report = json.loads(raw)
            for side in ("home", "away"):
                if side in coverage or [game["league"], game[side + "_id"]] not in report.get("scanned_teams", []):
                    continue
                reason = "gdelt_index_unavailable_and_no_team_review"
                if report["state"] == "ok":
                    reason = ("gdelt_no_match_without_team_review" if store.instant(at) - store.instant(checked)
                              <= timedelta(hours=2) else "gdelt_index_stale_without_team_review")
                coverage[side] = {"state": "unknown", "reason": reason, "source": CREDIT, "observed_at": checked}
            if len(coverage) == 2:
                break
    for side in ("home", "away"):
        review = checks["team_news"][side]
        leads = visible(db, game, at, side)
        acknowledged = review.get("reviewed_leads", ())
        remaining = [r for r in leads if r["key"] not in acknowledged or r["observed_at"] > review.get("reviewed_at", "")]
        if remaining:
            keys = sorted(r["key"] for r in remaining)
            material = {"source": CREDIT, "sha256": store.digest(keys), "observed_at": remaining[-1]["observed_at"],
                        "unreviewed_lead_count": len(keys), "unreviewed_leads": keys}
            if review["state"] in {"unknown", "clear"}:
                checks["team_news"][side] = dict(material, state="unassessed", reason="gdelt_club_links_await_review")
            else:
                review.update(unreviewed_leads=keys, unreviewed_lead_count=len(keys))
        elif side in coverage and review.get("reason") == "no_fixture_scoped_team_news_review":
            checks["team_news"][side] = coverage[side]


def command(args):
    from . import pregame, pilot

    checked = store.iso(datetime.now(UTC))
    with storage.database(args.data_dir) as db:
        if db is None:
            raise ValueError("football11 archive is unavailable")
        db.execute("BEGIN")
        matches = [meta for meta, _ in pilot._games(db, args.league, store.instant(checked)) if meta["key"] == args.fixture]
        game = pregame._bound_game(db, matches[0], checked, {}) if len(matches) == 1 else None
        if game is None:
            raise ValueError("fixture has no as-of native team binding")
        return {"source": CREDIT, "scope": "index_metadata", "as_of": checked, "league": args.league,
                "fixture": args.fixture, "leads": {side: visible(db, game, checked, side) for side in ("home", "away")}}
